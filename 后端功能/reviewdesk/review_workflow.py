"""A unified review workflow with single-use previews and independent billing receipts."""

import hashlib
import json
import time
from copy import deepcopy
from dataclasses import asdict
from typing import TYPE_CHECKING

from .analysis import analyze_sources
from .context import source_lines
from .models import SourceFile
from .providers import (
    pricing_info,
    provider_for_model,
    provider_label,
    review_output_tokens,
)
from .quality_dimensions import normalize_review_dimensions, normalize_specification
from .review_store import ReviewStore
from .service import ReviewService, render_report
from .storage import result_from_dict

if TYPE_CHECKING:
    from .workbench import Workbench

REVIEW_ENGINE_VERSION = "review-v5-quality-2-ruff-0.17.2"


class ReviewWorkflow:
    """Mixin for Workbench; its queue, lock and credentials remain the single owner."""

    def _review_store(self: "Workbench") -> ReviewStore:
        with self.lock:
            if not hasattr(self, "_reviews"):
                self._reviews = ReviewStore(self.directory / "reviews.db")
            return self._reviews

    @staticmethod
    def _review_parameters(request: dict) -> tuple:
        paths = request.get("paths", [])
        if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
            raise ValueError("审查范围必须是文件路径列表。")
        if type(request.get("use_ruff", True)) is not bool or type(request.get("use_ai", False)) is not bool:
            raise ValueError("审查开关必须为布尔值。")
        return tuple(request.get(key, default) for key, default in (
            ("revision_id", None), ("model", "deepseek-flash"), ("budget", 6000),
            ("strategy", "dependency"), ("category", "all"), ("max_cost_cny", "0.20"),
            ("use_ruff", True), ("evidence_selection", None))) + (
                tuple(sorted(set(paths))), tuple(normalize_review_dimensions(request.get('review_dimensions'))),
                request.get('specification_id') or None,
                request.get('_specification', {}).get('sha256'), request.get('git_scope_id') or None)

    def _resolve_review_request(self: "Workbench", request: dict, revision: dict) -> dict:
        """Resolve only immutable, same-project metadata from local stores."""
        request = deepcopy(request)
        request['review_dimensions'] = normalize_review_dimensions(request.get('review_dimensions'))
        request['_specification'], request['_git_scope'] = {}, None
        if request.get('specification_id'):
            saved = self.get_specification(revision['project_id'], request['specification_id'])
            request['_specification'] = normalize_specification({key: saved[key] for key in
                ('id', 'sha256', 'text', 'title', 'source', 'version', 'confirmed_by') if key in saved})
        if request.get('git_scope_id'):
            scope = self.get_git_scope(request['git_scope_id'])
            if scope['target_revision_id'] != revision['revision_id'] or scope['project_id'] != revision['project_id']:
                raise ValueError('Git 范围不属于当前目标版本，请重新选择。')
            request['_git_scope'] = scope
        return request

    @staticmethod
    def _review_fingerprint(parameters: tuple, use_ai: bool) -> str:
        data = {'parameters': parameters, 'use_ai': use_ai}
        return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                         separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()

    @staticmethod
    def _review_options(request: dict) -> dict:
        options = {key: request.get(key, default) for key, default in (
            ("model", "deepseek-flash"), ("budget", 6000), ("strategy", "dependency"),
            ("category", "all"), ("max_cost_cny", "0.20"))}
        options.update(review_dimensions=request.get('review_dimensions'), specification=request.get('_specification'))
        return options

    def _review_analysis(self, revision: dict, request: dict):
        paths = set(request.get("paths", []))
        scope = request.get('_git_scope')
        if scope:
            allowed_paths = set(scope['impact']['analysis_paths'])
            if paths - allowed_paths:
                raise ValueError('所选文件不在此次 Git 变更或已解析影响范围内。')
            paths = paths or allowed_paths
            if not paths:
                raise ValueError('此 Git 范围没有目标侧 Python 文件，请查看删除项的旧侧差异。')
        available = {source["path"] for source in revision["sources"]}
        if paths - available:
            raise ValueError("审查范围包含当前版本不存在的文件。")
        sources = [SourceFile(source["path"], source["content"], source["sha256"])
                   for source in revision["sources"] if not paths or source["path"] in paths]
        if not sources:
            raise ValueError("没有可审查的文件，请重新选择范围。")
        analysis = analyze_sources(sources)
        if request.get("use_ruff", True):
            from .ruff_adapter import check_sources
            findings, notes = check_sources(sources)
            analysis.findings.extend(findings)
            analysis.limitations.extend(notes)
        analysis.limitations.extend(revision["program"].get("limitations", []))
        if scope:
            analysis.limitations.extend(scope['limitations'])
        analysis.limitations = list(dict.fromkeys(analysis.limitations))
        return analysis

    def _target_review(self: "Workbench", revision: dict, request: dict) -> dict | None:
        selection = request.get("evidence_selection")
        if not selection:
            return None
        if request.get("paths"):
            raise ValueError("定向审查请使用所选证据作为范围。")
        hits = self.knowledge.selected_hits(revision["revision_id"], selection)
        if request.get('_git_scope') and any(hit['path'] not in request['_git_scope']['impact']['analysis_paths'] for hit in hits):
            raise ValueError('所选检索证据超出本次 Git 影响范围，请取消 Git 范围或重新选择证据。')
        return {"revision_id": revision["revision_id"], "project_name": revision["project_name"],
                "query": selection["query"], "hits": hits}

    def preview_review(self: "Workbench", request: dict) -> dict:
        """Freeze the exact analyzed files, context and cost options for ten minutes."""
        revision = self.get_revision(request["revision_id"])
        request = self._resolve_review_request(request, revision)
        parameters = self._review_parameters(request)
        analysis = self._review_analysis(revision, request)
        target = self._target_review(revision, request)
        context, _, upper, selected = ReviewService(persist=False).prepare_review_evidence(
            analysis, targeted=target, **self._review_options(request))
        identifier = self._register_preview("review", parameters=parameters, analysis=analysis,
                                            context=deepcopy(context), target=target)
        coverage = [{"path": source.path, "total_lines": len(source_lines(source.content)),
                     "included_lines": sum(end-start+1 for start, end in context.included_spans.get(source.path, []))}
                    for source in analysis.files]
        return {**selected, "preview_id": identifier, "context": context.text, "included_spans": context.included_spans,
                "estimated_tokens": context.estimated_tokens, "estimated_cost_cny": str(upper) if upper is not None else None,
                "limitations": list(dict.fromkeys(analysis.limitations + context.limitations)),
                "files": list(context.included_spans), "coverage": coverage,
                "max_output_tokens": review_output_tokens(request.get("model", "deepseek-flash")),
                **pricing_info(request.get("model", "deepseek-flash")),
                "model": request.get("model", "deepseek-flash"), 'review_dimensions': request['review_dimensions'],
                'specification': request['_specification'],
                'git_scope_id': request.get('git_scope_id')}

    def generate_review(self: "Workbench", request: dict) -> str:
        """Queue one review, consuming an AI confirmation only if submission succeeds."""
        identity = self.knowledge.revision_identity(request['revision_id'])
        request = self._resolve_review_request(request, identity)
        parameters = self._review_parameters(request)
        fingerprint = self._review_fingerprint(parameters, request.get('use_ai', False))
        previous = self.store.find_submission('review', request.get('client_request_id'), fingerprint)
        if previous:
            return previous
        model = request.get('model', 'deepseek-flash')
        key = self.key(provider_for_model(model)) if request.get("use_ai") else ""
        if request.get("use_ai") and not key:
            raise ValueError(f"请先在设置中填写 {provider_label(model)} API Key。")
        with self.lock:
            previous = self.store.find_submission('review', request.get('client_request_id'), fingerprint)
            if previous:
                return previous
            preview = None
            if request.get("use_ai"):
                preview = self.previews.get(request.get("preview_id"))
                if (not preview or preview.get("kind") != "review"
                        or time.monotonic() - preview["created"] >= 600
                        or preview["parameters"] != parameters):
                    raise ValueError("请重新预览并确认本次审查的源码与费用。")
                # The queue takes ownership of this one-use snapshot. Revalidate its
                # evidence before sending rather than deep-copying the entire graph.

            def review(job: str) -> dict:
                self.store.record_stage(job, 'analyzing', '核对源码版本、需求快照和三方向范围')
                self.store.update_job(job, "running", 15, "检查当前版本的源码与本地规则")
                if preview:
                    self.knowledge.require_revision(request["revision_id"])
                    analysis, target = preview["analysis"], preview["target"]
                else:
                    revision = self.get_revision(request["revision_id"])
                    analysis = self._review_analysis(revision, request)
                    target = self._target_review(revision, request)
                self.store.update_job(job, "running", 45, "正在审查；模型失败时保留本地检查结果")
                result = ReviewService(persist=False).review(
                    analysis, identity["project_name"], use_api=bool(request.get("use_ai")), api_key=key,
                    prepared_context=preview["context"] if preview else None, targeted=target,
                    usage_callback=lambda status, usage: self.store.record_usage(job, status, asdict(usage)),
                    **self._review_options(request))
                scope = request.get('_git_scope')
                if scope:
                    from .git_review import classify_findings
                    result.git_scope = {key: scope[key] for key in ('id', 'base_commit', 'head_commit',
                        'merge_base_commit', 'comparison_base_commit', 'base_revision_id', 'target_revision_id',
                        'workspace', 'changes', 'impact', 'limitations') if key in scope}
                    result.coverage['finding_origins'] = classify_findings(result.findings, scope)
                result.coverage.update(selected_paths=[source.path for source in analysis.files],
                                       revision_id=request['revision_id'], git_scope_id=request.get('git_scope_id'))
                report = result.to_dict()
                self.store.save_checkpoint(job, 'review_result',
                                           {'revision_id': request['revision_id'], 'report': report})
                self.store.record_stage(job, 'result_ready', '完整审查结果已保存为恢复记录；后续失败可恢复保存。')
                self.store.update_job(job, "running", 90, "保存审查报告与问题状态")
                self.store.record_stage(job, 'saving_report', '保存报告与核查状态')
                saved = self._review_store().save(request["revision_id"], report, task_id=job)
                self.store.record_stage(job, 'report_saved', '报告已保存')
                return {"review_id": saved["id"], "revision_id": request["revision_id"],
                        "mode": result.mode, "finding_count": len(result.findings)}

            identifier = self.submit("review", review, client_request_id=request.get('client_request_id'), fingerprint=fingerprint)
            if preview:
                self.previews.pop(request["preview_id"], None)
            return identifier

    def get_review(self: "Workbench", identifier: str) -> dict:
        """Load a complete report with revision identity and triage statuses."""
        return self._review_store().get(identifier)

    def list_reviews(self: "Workbench", revision_id: str) -> list[dict]:
        """List reports belonging only to the selected version."""
        self.knowledge.require_revision(revision_id)
        return self._review_store().list(revision_id)

    def update_finding(self: "Workbench", identifier: str, index: int, status: str, judgment_note: str | None = None) -> dict:
        """Mark a finding for manual review without modifying reviewed code."""
        return self._review_store().update_finding(identifier, index, status, judgment_note)

    def review_download(self: "Workbench", identifier: str, format: str = "md") -> str:
        """Render the latest persisted statuses as Markdown or JSON."""
        return render_report(result_from_dict(self.get_review(identifier)["report"]), format)

    def delete_revision_reviews(self: "Workbench", revision_ids: list[str]) -> None:
        """Called under the owning Workbench lock when a project is deleted."""
        self._review_store().delete_revisions(revision_ids)
