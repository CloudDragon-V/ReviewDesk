"""Loopback-only HTTP surface for the packaged Vue reading workspace."""

from contextlib import asynccontextmanager
import hmac
from pathlib import Path
import secrets
import sys
from typing import Annotated, Callable, Literal
from urllib.parse import urlsplit, quote

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .analysis import MAX_FILES, MAX_FILE_BYTES
from .api import MODELS
from .providers import REVIEW_MODELS, review_model_options
from .project_memory import FIELD_LIMIT, get_memory, save_memory
from .languages import supported_languages
from .lab_evidence import preview_lab_evidence
from .editor_chat import MAX_REPLY_CHARS, editor_reply, prepare_editor_request
from .chat_stream import stream_editor_reply
from .workbench import APP_VERSION, BUILD_ID, Workbench


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class SourceInput(Input):
    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=262144)


class FileAddition(Input):
    path: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(max_length=4 * ((MAX_FILE_BYTES + 2) // 3))


class ChatMessage(Input):
    role: Literal['user', 'assistant']
    content: str = Field(min_length=1, max_length=MAX_REPLY_CHARS)


class ChatInput(SourceInput):
    model: str = Field(min_length=1, max_length=60)
    question: str = Field(min_length=1, max_length=4000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=8)
    max_cost_cny: str | None = Field(default=None, max_length=30)


class AppendFilesInput(Input):
    files: list[FileAddition] = Field(min_length=1, max_length=MAX_FILES)


class FilePathInput(Input):
    path: str = Field(min_length=1, max_length=500)


class EditorOpenInput(FilePathInput):
    revision_id: str = Field(min_length=1, max_length=100)


class EditorSaveInput(EditorOpenInput):
    content: str = Field(max_length=262144)
    expected_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    disk_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class EditorFormatInput(Input):
    content: str = Field(max_length=262144)


class GenerationDraft(SourceInput):
    expected_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    disk_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class GenerationInput(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    active_path: str = Field(default='', max_length=500)
    drafts: list[GenerationDraft] = Field(default_factory=list, max_length=MAX_FILES)
    model: str = Field(default='deepseek-flash', max_length=128)
    max_cost_cny: str | None = Field(default=None, max_length=30)
    max_cost_usd: str | None = Field(default=None, max_length=30)
    budget: int = Field(default=24000, ge=2000, le=64000, strict=True)
    mode: Literal['ai', 'demo', 'ollama'] = 'ai'
    include_paths: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(default_factory=list, max_length=MAX_FILES)
    plan_note: str = Field(default='', max_length=1000)


class ProjectMemoryInput(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    requirements: str = Field(max_length=FIELD_LIMIT)
    conventions: str = Field(max_length=FIELD_LIMIT)
    enabled: StrictBool
    version: int = Field(ge=0, strict=True)


class GenerationStart(Input):
    preview_id: str = Field(min_length=1, max_length=100)


class GenerationApply(Input):
    proposal_id: str = Field(min_length=1, max_length=100)
    revision_id: str = Field(min_length=1, max_length=100)


class SemanticSearch(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    query: str = Field(min_length=1, max_length=500)
    model: str = Field(default='', max_length=128)


class ProfileRequest(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    entry_path: str = Field(min_length=1, max_length=500)
    stdin: str = Field(default='', max_length=65536)
    confirmed: StrictBool


class AcceptanceCase(Input):
    mode: Literal['function', 'stdio']
    path: str = Field(min_length=1, max_length=500)
    function: str = Field(default='', max_length=128)
    input: str = Field(max_length=2000)
    expected: str = Field(max_length=2000)


class AcceptanceConfirm(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    cases: list[AcceptanceCase] = Field(min_length=1, max_length=10)


class AcceptanceRun(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    suite_id: str = Field(min_length=1, max_length=100)
    confirmed: StrictBool


class ExecutionCompileInput(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    drafts: list[GenerationDraft] = Field(default_factory=list, max_length=MAX_FILES)


class ExecutionStartInput(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    entry_path: str = Field(min_length=1, max_length=500)
    interpreter_path: str = Field(default='', max_length=2000)
    args: list[Annotated[str, Field(max_length=2000)]] = Field(default_factory=list, max_length=32)
    stdin: str = Field(default='', max_length=65536)
    timeout_seconds: int = Field(default=30, ge=1, le=300, strict=True)


class CatchRecord(Input):
    count: int = Field(gt=0)
    best: float = Field(gt=0, allow_inf_nan=False)


class LastCatch(Input):
    id: str = Field(min_length=1, max_length=100)
    size: float = Field(gt=0, allow_inf_nan=False)


class FishingState(Input):
    biteAt: int | None = Field(default=None, ge=0)
    records: dict[str, CatchRecord] = Field(default_factory=dict, max_length=1000)
    lastCatch: LastCatch | None = None


class FishingSaveInput(Input):
    revision: int = Field(ge=0)
    state: FishingState


class NewProjectInput(Input):
    project_name: str = Field(default="未命名 Python 项目", min_length=1, max_length=150)


class ImportInput(Input):
    project_name: str = Field(default="我的 Python 项目", max_length=150)
    language: str = Field(default="python", max_length=40)
    files: list[SourceInput] = Field(min_length=1, max_length=MAX_FILES)
    project_id: str | None = Field(default=None, max_length=100)
    root_prefix: str | None = Field(default=None, max_length=500)
    new_project: StrictBool = False


class FolderInput(Input):
    path: str = Field(min_length=1, max_length=2000)
    project_name: str = Field(default="", max_length=150)
    language: str = Field(default="python", max_length=40)
    project_id: str | None = Field(default=None, max_length=100)
    new_project: StrictBool = False


class SearchTerms(Input):
    query: str = Field(min_length=1, max_length=2000)
    groups: list[str] = Field(default_factory=list, max_length=3)
    strategy: Literal["fixed", "keyword", "hybrid"] = "hybrid"


class KnowledgeSearchInput(SearchTerms):
    revision_id: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=8, ge=1, le=50)


class EvidenceSelection(SearchTerms):
    unit_ids: list[str] = Field(default_factory=list, max_length=50)


class ManualInput(Input):
    revision_id: str = Field(min_length=1, max_length=100)
    use_ai: StrictBool = False
    model: str = Field(default="deepseek-flash", max_length=60)
    max_cost_cny: str = Field(default="0.20", max_length=30)
    focus: str = Field(default="", max_length=2000)
    budget: int = Field(default=24000, ge=2000, le=64000, strict=True)
    preview_id: str | None = Field(default=None, max_length=100)
    detail: Literal['summary', 'detailed'] = 'summary'
    scope_path: str = Field(default='', max_length=500)
    scope_symbol: str = Field(default='', max_length=2000)
    evidence_selection: EvidenceSelection | None = None


class ReviewInput(Input):
    evidence_selection: EvidenceSelection | None = None
    revision_id: str = Field(min_length=1, max_length=100)
    use_ai: StrictBool = False
    use_ruff: StrictBool = True
    paths: list[str] = Field(default_factory=list, max_length=MAX_FILES)
    model: str = Field(default='deepseek-flash', max_length=60)
    budget: int = Field(default=6000, ge=256, le=32000, strict=True)
    strategy: Literal['dependency', 'truncate'] = 'dependency'
    category: Literal['all', 'correctness', 'redundancy', 'optimization'] = 'all'
    max_cost_cny: str = Field(default='0.20', max_length=30)
    preview_id: str | None = Field(default=None, max_length=100)
    review_dimensions: list[Literal['robustness', 'functionality', 'efficiency']] = Field(
        default_factory=lambda: ['robustness', 'functionality', 'efficiency'], min_length=1, max_length=3)
    specification_id: str | None = Field(default=None, max_length=100)
    git_scope_id: str | None = Field(default=None, max_length=100)
    client_request_id: str | None = Field(default=None, min_length=8, max_length=100)


class SpecificationInput(Input):
    text: str = Field(min_length=1, max_length=8000)
    title: str = Field(default='', max_length=200)
    source: Literal['user_requirement', 'interface_contract', 'test_expectation', 'readme', 'comment'] = 'user_requirement'
    version: str = Field(default='', max_length=120)
    confirmed_by: str = Field(default='', max_length=120)


class GitImportInput(Input):
    name: str = Field(default='Git 变更项目', max_length=150)
    repo_path: str = Field(min_length=1, max_length=2000)
    base_ref: str = Field(default='HEAD~1', min_length=1, max_length=500)
    head_ref: str = Field(default='HEAD', min_length=1, max_length=500)
    project_id: str | None = Field(default=None, max_length=100)


class EvidenceInput(Input):
    kind: Literal['test', 'benchmark', 'profile']
    status: Literal['not_run', 'passed', 'failed']
    source_hashes: dict[str, str] = Field(max_length=MAX_FILES)
    commit: str | None = Field(default=None, max_length=64)
    environment: dict = Field(default_factory=dict, max_length=50)
    command: str = Field(default='', max_length=1000)
    summary: str = Field(default='', max_length=4000)
    metrics: dict = Field(default_factory=dict, max_length=50)
    exit_code: int | None = Field(default=None, strict=True)
    git_scope_id: str | None = Field(default=None, max_length=100)


class VerificationInput(Input):
    index: int = Field(ge=0, strict=True)
    expected_event_id: str | None = Field(default=None, min_length=1, max_length=100)
    verification_status: Literal['unverified', 'supported', 'refuted', 'inconclusive']
    method: Literal['human_review', 'user_test', 'user_benchmark'] = 'human_review'
    note: str = Field(min_length=1, max_length=4000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=20)
    fix_commit: str | None = Field(default=None, max_length=64)


class BenchmarkComparisonInput(Input):
    base_evidence_id: str = Field(min_length=1, max_length=100)
    target_evidence_id: str = Field(min_length=1, max_length=100)
    correctness_evidence_ids: list[str] = Field(default_factory=list, max_length=20)
    goal: Literal['lower', 'higher']


class FindingStatus(Input):
    index: int = Field(ge=0, strict=True)
    status: Literal['new', 'accepted', 'ignored']
    judgment_note: str | None = None


class PreferencesInput(Input):
    model: str = Field(default='deepseek-flash', max_length=60)
    review_model: str = Field(default='deepseek-flash', max_length=60)
    max_cost_cny: str = Field(default='0.20', max_length=30)
    openai_max_cost_cny: str = Field(default='5.00', max_length=30)
    budget: int = Field(default=6000, ge=256, le=32000, strict=True)
    manual_budget: int = Field(default=24000, ge=2000, le=64000, strict=True)
    manual_detail: Literal['summary', 'detailed'] = 'summary'


class WorkspaceLayoutInput(Input):
    explorer: StrictBool = True
    details: StrictBool = True
    bottom: StrictBool = False
    navigationExpanded: StrictBool = False
    projectExpanded: StrictBool = False
    explorerWidth: int = Field(default=228, ge=180, le=360, strict=True)
    detailsWidth: int = Field(default=360, ge=300, le=560, strict=True)


class ProviderInput(Input):
    provider: Literal['deepseek', 'openai'] = 'deepseek'


class KeyInput(ProviderInput):
    key: str = Field(min_length=1, max_length=512)
    remember: StrictBool = True


class RewriteInput(Input):
    query: str = Field(min_length=1, max_length=2000)
    model: str = Field(default="deepseek-flash", max_length=60)
    max_cost_cny: str = Field(default="0.20", max_length=30)


class SendRewrite(Input):
    preview_id: str = Field(min_length=1, max_length=100)


def frontend_directory() -> Path:
    """Use bundled static resources or the source tree's Vite production build."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "web"
    return Path(__file__).resolve().parents[2] / "前端功能" / "web" / "dist"


def create_app(directory: Path | None = None, frontend: Path | None = None,
               shutdown: Callable[[], None] | None = None) -> FastAPI:
    """Create an isolated app; secrets remain in backend memory/OS credentials."""
    workspace = Workbench(directory)
    static = (frontend or frontend_directory()).resolve()
    token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        workspace.close()

    app = FastAPI(title="ReviewDesk 阅读工作台", version=APP_VERSION,
                  docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.workspace = workspace
    app.state.token = token

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        try:
            hostname = urlsplit("//" + request.headers.get("host", "")).hostname
        except ValueError:
            return JSONResponse({"detail": "无效的本机地址。"}, status_code=403)
        if hostname not in {"127.0.0.1", "localhost", "::1"}:
            return JSONResponse({"detail": "本地工作台仅接受本机访问。"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            return JSONResponse({"detail": "已拒绝其他网页发起的跨来源请求。"}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "已拒绝跨站请求。"}, status_code=403)
        if request.url.path.startswith("/api/") and request.url.path != "/api/bootstrap":
            supplied = request.headers.get("x-reviewdesk-token", "")
            is_document = (request.url.path.endswith('/download')
                           or (request.url.path.startswith('/api/manuals/')
                               and (request.url.path.endswith('/bundle') or '/parts/' in request.url.path)))
            if is_document and request.method == "GET":
                supplied = supplied or request.query_params.get("token", "")
            if not hmac.compare_digest(supplied.encode("utf-8"), token.encode("ascii")):
                return JSONResponse({"detail": "会话已过期，请刷新工作台。"}, status_code=403)
        if request.method in {"POST", "PUT", "PATCH"}:
            lab_upload = request.method == "POST" and request.url.path == "/api/lab/evidence-preview"
            expected_type = "application/zip" if lab_upload else "application/json"
            if request.headers.get("content-type", "").split(";")[0].strip() != expected_type:
                detail = "请选择 ZIP 实验包。" if lab_upload else "请求必须使用 JSON 格式。"
                return JSONResponse({"detail": detail}, status_code=415)
            maximum = 12 * 1024 * 1024
            try:
                if int(request.headers.get("content-length", "0")) > maximum:
                    return JSONResponse({"detail": "上传数据超过 12 MiB 限制。"}, status_code=413)
            except ValueError:
                return JSONResponse({"detail": "无效的请求长度。"}, status_code=400)
            pieces, size = [], 0
            async for part in request.stream():
                size += len(part)
                if size > maximum:
                    return JSONResponse({"detail": "上传数据超过 12 MiB 限制。"}, status_code=413)
                pieces.append(part)
            request._body = b"".join(pieces)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ValueError)
    @app.exception_handler(RuntimeError)
    async def bad_request(request: Request, exc: ValueError | RuntimeError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Pydantic's default payload can echo a password or an entire source file.
        fields = [".".join(str(part) for part in error["loc"][1:]) for error in exc.errors()]
        return JSONResponse({"detail": "输入格式不正确，请检查：" + "、".join(fields[:6])}, status_code=422)

    @app.get("/api/bootstrap")
    def bootstrap():
        keys = {provider: bool(workspace.key(provider)) for provider in ('deepseek', 'openai')}
        return {"application": "ReviewDesk", "token": token, "version": APP_VERSION, "build_id": BUILD_ID,
                "execution_active": workspace.execution_active(),
                "languages": supported_languages(),
                "models": list(MODELS), "has_key": keys['deepseek'], "review_models": review_model_options(), "keys": keys,
                "retrieval": "符号与关键词检索 + 调用关系扩展", "character_threshold": 5000}

    _register_editor_routes(app, workspace)
    _register_project_routes(app, workspace)
    _register_search_routes(app, workspace)
    _register_review_routes(app, workspace)
    _register_document_routes(app, workspace)
    _register_settings_routes(app, workspace)
    # The Vue fallback must follow every API route.
    _register_shell_routes(app, workspace, static, shutdown)
    return app


def _register_editor_routes(app: FastAPI, workspace: Workbench) -> None:
    """Create and edit projects, including explicit generation and execution."""
    @app.get("/api/projects")
    def projects():
        return {"projects": workspace.knowledge.list_projects()}

    @app.post("/api/projects")
    def create_project(payload: NewProjectInput):
        return {"job_id": workspace.create_empty_project(payload.project_name)}

    @app.post("/api/chat")
    def chat(payload: ChatInput):
        return editor_reply(workspace, **payload.model_dump())

    @app.post("/api/chat/stream")
    def chat_stream(payload: ChatInput):
        request = prepare_editor_request(workspace, **payload.model_dump())
        return StreamingResponse(stream_editor_reply(request), media_type="application/x-ndjson")

    @app.post('/api/editor/open')
    def editor_open(payload: EditorOpenInput):
        return workspace.open_editor(payload.revision_id, payload.path)

    @app.get('/api/ollama/models')
    def ollama_models():
        from .ollama_client import list_models
        return list_models()

    @app.post('/api/lab/search')
    def semantic_search(payload: SemanticSearch):
        from .semantic_search import start_search
        return {'job_id': start_search(workspace, **payload.model_dump())}

    @app.get('/api/lab/architecture/{revision_id}')
    def architecture_map(revision_id: str):
        from .project_insights import architecture
        return architecture(workspace, revision_id)

    @app.post('/api/lab/profile')
    def profile_project(payload: ProfileRequest):
        from .project_insights import start_profile
        return {'job_id': start_profile(workspace, **payload.model_dump())}

    @app.get('/api/lab/metrics/{revision_id}')
    def generation_metrics(revision_id: str):
        from .generation_metrics import evaluation
        return evaluation(workspace, revision_id)

    @app.get('/api/acceptance/{revision_id}')
    def acceptance_history(revision_id: str):
        from .acceptance import history
        return history(workspace, revision_id)

    @app.post('/api/acceptance/confirm')
    def confirm_acceptance(payload: AcceptanceConfirm):
        from .acceptance import confirm_suite
        return confirm_suite(workspace, **payload.model_dump())

    @app.post('/api/acceptance/run')
    def run_acceptance(payload: AcceptanceRun):
        from .acceptance import start_run
        return {'job_id': start_run(workspace, **payload.model_dump())}

    @app.get('/api/execution/runtime')
    def execution_runtime():
        return workspace.execution().runtime_info()

    @app.post('/api/execution/compile')
    def execution_compile(payload: ExecutionCompileInput):
        return workspace.execution().compile(**payload.model_dump())

    @app.post('/api/execution/start')
    def execution_start(payload: ExecutionStartInput):
        return {'run_id': workspace.execution().start(**payload.model_dump())}

    @app.get('/api/execution/runs')
    def execution_runs():
        return workspace.execution().list_runs()

    @app.get('/api/execution/runs/{run_id}')
    def execution_run(run_id: str):
        return workspace.execution().get(run_id)

    @app.post('/api/execution/runs/{run_id}/stop')
    def execution_stop(run_id: str, payload: Input):
        return workspace.execution().stop(run_id)

    @app.get('/api/generation/memory/{revision_id}')
    def generation_memory(revision_id: str):
        return get_memory(workspace, revision_id)

    @app.post('/api/generation/memory')
    def update_generation_memory(payload: ProjectMemoryInput):
        return save_memory(workspace, **payload.model_dump())

    @app.post('/api/generation/preview')
    def generation_preview(payload: GenerationInput):
        from .generation_workflow import preview_generation
        return preview_generation(workspace, **payload.model_dump())

    @app.post('/api/generation/generate')
    def generation_generate(payload: GenerationStart):
        from .generation_workflow import start_generation
        return {'job_id': start_generation(workspace, payload.preview_id)}

    @app.post('/api/generation/apply')
    def generation_apply(payload: GenerationApply):
        from .generation_workflow import apply_generation
        return {'job_id': apply_generation(workspace, payload.proposal_id, payload.revision_id)}

    @app.post('/api/generation/demo')
    def generation_demo(payload: Input):
        from .intent_precompile import DEMO_FILES
        return {'job_id': workspace.import_files('需求块生成示例',
            [{'path': path, 'content': content} for path, content in DEMO_FILES.items()], new_project=True)}

    @app.get('/api/generation/notebook/{revision_id}')
    def generation_notebook(revision_id: str):
        from .generation_workflow import notebook
        return notebook(workspace, revision_id)

    @app.post('/api/revisions/{identifier}/files')
    def append_files(identifier: str, payload: AppendFilesInput):
        return {'job_id': workspace.append_files(identifier, [entry.model_dump() for entry in payload.files])}

    @app.post('/api/revisions/{identifier}/files/delete')
    def delete_file(identifier: str, payload: FilePathInput):
        return {'job_id': workspace.delete_file(identifier, payload.path)}

    @app.post('/api/editor/save')
    def editor_save(payload: EditorSaveInput):
        return {'job_id': workspace.save_editor(payload.model_dump())}

    @app.post('/api/editor/format')
    def editor_format(payload: EditorFormatInput):
        from .editor_workflow import format_python
        return {'content': format_python(payload.content)}


def _register_project_routes(app: FastAPI, workspace: Workbench) -> None:
    """Import sources and expose jobs, versions and supporting evidence."""
    @app.post("/api/import")
    def import_files(payload: ImportInput):
        return {"job_id": workspace.import_files(payload.project_name,
                                                 [f.model_dump() for f in payload.files], payload.language,
                                                 project_id=payload.project_id, root_prefix=payload.root_prefix,
                                                 new_project=payload.new_project)}

    @app.post("/api/import-folder")
    def import_folder(payload: FolderInput):
        return {"job_id": workspace.import_folder(payload.project_name, payload.path, payload.language,
                                                  project_id=payload.project_id)}

    @app.post('/api/projects/{identifier}/refresh')
    def refresh_project(identifier: str, payload: Input):
        return {'job_id': workspace.refresh_project(identifier)}

    @app.post("/api/demo")
    def demo():
        return {"job_id": workspace.import_demo()}

    @app.get("/api/jobs/{identifier}")
    def job(identifier: str):
        return workspace.store.get_job(identifier)

    @app.get("/api/jobs")
    def jobs(limit: int = Query(default=50, ge=1, le=100)):
        return {"jobs": workspace.store.list_jobs(limit)}

    @app.post('/api/jobs/{identifier}/cancel')
    def cancel_job(identifier: str, payload: Input):
        return workspace.cancel_job(identifier)

    @app.post('/api/jobs/{identifier}/recover')
    def recover_job(identifier: str, payload: Input):
        workspace.recover_review_job(identifier)
        return {'job_id': identifier}

    @app.post('/api/git/import')
    def import_git(payload: GitImportInput):
        return {'job_id': workspace.import_git(payload.model_dump())}

    @app.get('/api/git/scopes/{identifier}')
    def git_scope(identifier: str):
        return workspace.get_git_scope(identifier)

    @app.get('/api/projects/{identifier}/git-scopes')
    def git_scopes(identifier: str):
        return {'scopes': workspace.list_git_scopes(identifier)}

    @app.get('/api/projects/{identifier}/specifications')
    def specifications(identifier: str):
        return {'specifications': workspace.list_specifications(identifier)}

    @app.post('/api/projects/{identifier}/specifications')
    def create_specification(identifier: str, payload: SpecificationInput):
        return workspace.create_specification(identifier, payload.model_dump())

    @app.get('/api/revisions/{identifier}/evidence')
    def evidence(identifier: str):
        return {'evidence': workspace.list_evidence(identifier)}

    @app.post('/api/lab/evidence-preview')
    async def preview_experiment(request: Request):
        return preview_lab_evidence(await request.body())

    @app.post('/api/revisions/{identifier}/evidence')
    def import_evidence(identifier: str, payload: EvidenceInput):
        return workspace.import_evidence(identifier, payload.model_dump(exclude_none=True))

    @app.get("/api/projects/{identifier}/revisions")
    def revisions(identifier: str):
        return {"revisions": workspace.knowledge.list_revisions(identifier)}

    @app.get("/api/projects/{identifier}/journal")
    def project_journal(identifier: str, limit: int = Query(default=50, ge=1, le=100),
                        cursor: str | None = Query(default=None, max_length=512)):
        return workspace.project_journal(identifier, limit, cursor)

    @app.delete("/api/projects/{identifier}")
    def delete_project(identifier: str):
        workspace.delete_project(identifier)
        return {"ok": True}

    @app.get("/api/revisions/{identifier}")
    def revision(identifier: str):
        # SQLite rows and the stored JSON snapshot already contain only JSON values.
        # Serialize once in this worker, avoiding a second recursive walk on the event loop.
        return JSONResponse(workspace.get_revision(identifier))


def _register_search_routes(app: FastAPI, workspace: Workbench) -> None:
    """Search indexed code and preview query rewrites."""
    @app.post("/api/query-rewrite/preview")
    def preview_query_rewrite(payload: RewriteInput):
        return workspace.preview_rewrite(payload.query, payload.model, payload.max_cost_cny)

    @app.post("/api/query-rewrite")
    def send_query_rewrite(payload: SendRewrite):
        return {"job_id": workspace.start_rewrite(payload.preview_id)}

    @app.get("/api/search")
    def search(revision_id: str, q: str, strategy: str = "hybrid"):
        return {"results": workspace.knowledge.search(revision_id, q, strategy=strategy)}

    @app.post("/api/knowledge/search")
    def search_groups(payload: KnowledgeSearchInput):
        return {"results": workspace.knowledge.search_grouped(**payload.model_dump())}


def _register_review_routes(app: FastAPI, workspace: Workbench) -> None:
    """Review, verify, compare and export findings."""
    @app.post('/api/review/preview')
    def preview_review(payload: ReviewInput):
        return workspace.preview_review(payload.model_dump())

    @app.post('/api/review')
    def generate_review(payload: ReviewInput):
        return {'job_id': workspace.generate_review(payload.model_dump())}

    @app.get('/api/reviews')
    def reviews(revision_id: str):
        return {'reviews': workspace.list_reviews(revision_id)}

    @app.get('/api/reviews/{identifier}')
    def review(identifier: str):
        return workspace.get_review(identifier)

    @app.post('/api/reviews/{identifier}/findings')
    def finding_status(identifier: str, payload: FindingStatus):
        return workspace.update_finding(identifier, payload.index, payload.status, payload.judgment_note)

    @app.post('/api/reviews/{identifier}/verification')
    def verify_finding(identifier: str, payload: VerificationInput):
        return workspace.verify_finding(identifier, payload.index, payload.model_dump(exclude={'index'}))

    @app.get('/api/reviews/{identifier}/verification-events')
    def verification_events(identifier: str):
        return {'events': workspace.list_verification_events(identifier)}

    @app.get('/api/review-comparison')
    def compare_reviews(base_review_id: str, target_review_id: str):
        return workspace.compare_reviews(base_review_id, target_review_id)

    @app.post('/api/benchmark-comparison')
    def compare_benchmarks(payload: BenchmarkComparisonInput):
        from .benchmark_comparison import compare_benchmarks as compare
        return compare(workspace, payload.model_dump())

    @app.get('/api/reviews/{identifier}/download')
    def review_download(identifier: str, format: Literal['md', 'json'] = 'md'):
        text = workspace.review_download(identifier, format)
        return Response(text.encode('utf-8'), media_type='application/json' if format == 'json' else 'text/markdown',
                        headers={'Content-Disposition': f'attachment; filename="ReviewDesk-{identifier}.{format}"'})


def _register_document_routes(app: FastAPI, workspace: Workbench) -> None:
    """Generate, read and export revision-specific manuals."""
    @app.post("/api/manual/preview")
    def preview(payload: ManualInput):
        return workspace.preview_manual(payload.model_dump())

    @app.post("/api/manual")
    def generate_manual(payload: ManualInput):
        return {"job_id": workspace.generate_manual(payload.model_dump())}

    @app.get("/api/manuals")
    def manuals(revision_id: str):
        workspace.knowledge.require_revision(revision_id)
        return {"manuals": workspace.store.list_manuals(revision_id)}

    @app.get("/api/manuals/{identifier}")
    def manual(identifier: str):
        return workspace.store.get_manual(identifier)

    @app.post("/api/manuals/{identifier}/export")
    def export_manual(identifier: str, payload: Input):
        return workspace.export_manual(identifier)

    @app.get("/api/manuals/{identifier}/download")
    def download(identifier: str):
        result = workspace.store.get_manual(identifier)
        filename = quote(f"代码说明书_{identifier[:8]}.md")
        return Response(result["markdown"].encode("utf-8"), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + filename})

    @app.get('/api/manuals/{identifier}/parts/{part_id}')
    def download_part(identifier: str, part_id: str):
        part = workspace.store.manual_part(identifier, part_id)
        return Response(part['markdown'].encode('utf-8'), media_type='text/markdown; charset=utf-8',
                        headers={'Content-Disposition': f'attachment; filename="part-{part_id}.md"'})

    @app.get('/api/manuals/{identifier}/bundle')
    def download_bundle(identifier: str):
        return Response(workspace.store.manual_bundle(identifier), media_type='application/zip',
                        headers={'Content-Disposition': f'attachment; filename="manual-{identifier}.zip"'})

    @app.get("/api/compare")
    def compare(base_id: str, target_id: str):
        return workspace.knowledge.compare_revisions(base_id, target_id)


def _register_settings_routes(app: FastAPI, workspace: Workbench) -> None:
    """Manage provider settings, preferences and diagnostics."""
    @app.post("/api/settings/key")
    def save_key(payload: KeyInput):
        workspace.set_key(payload.key, payload.remember, payload.provider)
        return {"ok": True, "has_key": True, "provider": payload.provider}

    @app.delete("/api/settings/key")
    def delete_key(provider: Literal['deepseek', 'openai'] = 'deepseek'):
        workspace.delete_key(provider)
        return {"ok": True, "has_key": False, "provider": provider}

    @app.post('/api/settings/check-key')
    def check_key(payload: ProviderInput):
        from .api import DeepSeekClient
        from .openai_api import OpenAIClient
        key = workspace.key(payload.provider)
        if not key:
            raise ValueError('请先填写并保存 API Key。')
        if payload.provider == 'openai':
            OpenAIClient(key, timeout=15).check_connection()
            return {'ok': True, 'available': True, 'provider': 'openai',
                    'message': '已连接 OpenAI，密钥验证成功。'}
        response = DeepSeekClient(key, timeout=15).check_connection()
        return {'ok': True, 'available': bool(response.get('is_available')), 'provider': 'deepseek',
                'message': '已连接 DeepSeek。' if response.get('is_available') else '密钥有效，但余额或账户状态暂不可用。'}

    @app.get('/api/fishing')
    def fishing():
        return workspace.store.fishing_save()

    @app.post('/api/fishing')
    def save_fishing(payload: FishingSaveInput):
        return workspace.store.fishing_save(payload.revision, payload.state.model_dump())

    @app.get('/api/settings/preferences')
    def preferences():
        saved = workspace.store.get_preferences()
        result = {**PreferencesInput().model_dump(), **saved}
        if 'review_model' not in saved:
            result['review_model'] = saved.get('model', 'deepseek-flash')
        return result

    @app.post('/api/settings/preferences')
    def save_preferences(payload: PreferencesInput):
        from decimal import Decimal, InvalidOperation
        if payload.model not in MODELS:
            raise ValueError('请选择支持的模型。')
        if payload.review_model not in REVIEW_MODELS:
            raise ValueError('请选择支持的审查模型。')
        try:
            for value in (payload.max_cost_cny, payload.openai_max_cost_cny):
                cap = Decimal(value)
                if not cap.is_finite() or not 0 < cap <= 100:
                    raise ValueError()
        except (InvalidOperation, ValueError):
            raise ValueError('单次费用上限必须大于零且不超过 100 元。') from None
        return workspace.store.save_preferences(payload.model_dump())

    @app.get('/api/settings/layout')
    def workspace_layout():
        return {**WorkspaceLayoutInput().model_dump(), **workspace.store.get_preferences().get('workspace_layout', {})}

    @app.post('/api/settings/layout')
    def save_workspace_layout(payload: WorkspaceLayoutInput):
        return workspace.store.save_preferences({'workspace_layout': payload.model_dump()})['workspace_layout']

    @app.get('/api/diagnostics/download')
    def diagnostics():
        import json
        import platform
        from .models import utc_now
        data = {'version': APP_VERSION, 'build_id': BUILD_ID, 'generated_at': utc_now(),
                'python': platform.python_version(), 'platform': platform.system(),
                'jobs': [{key: job.get(key) for key in ('id', 'kind', 'status', 'progress', 'request_status', 'created_at')}
                         for job in workspace.store.list_jobs(50)],
                'note': '不包含源码、密钥、项目路径或模型正文。'}
        return Response(json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'), media_type='application/json',
                        headers={'Content-Disposition': 'attachment; filename="ReviewDesk-diagnostics.json"'})


def _register_shell_routes(app: FastAPI, workspace: Workbench, static: Path,
                           shutdown: Callable[[], None] | None) -> None:
    """Serve the frontend shell and allow orderly shutdown."""
    @app.post("/api/shutdown")
    def stop():
        if workspace.pending:
            raise ValueError("任务尚未结束，请完成后再退出后台。")
        if workspace.execution_active():
            raise ValueError('项目程序仍在运行，请先在“编译 / 运行”窗口停止它，再退出后台。')
        if shutdown:
            shutdown()
        return {"ok": True}

    @app.get("/{resource:path}")
    def frontend_file(resource: str):
        if resource.startswith("api/"):
            return JSONResponse({"detail": "接口不存在。"}, status_code=404)
        target = (static / (resource or "index.html")).resolve()
        if not target.is_relative_to(static):
            return JSONResponse({"detail": "文件不存在。"}, status_code=404)
        if not target.is_file():
            # Vue history routes get the shell; unknown assets do not.
            if "." in resource or resource.startswith("assets/"):
                return JSONResponse({"detail": "文件不存在。"}, status_code=404)
            target = static / "index.html"
        if not target.is_file():
            return JSONResponse({"detail": "前端尚未构建，请执行新版构建脚本。"}, status_code=503)
        return FileResponse(target)
