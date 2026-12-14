"""Durable work states and beginner manuals, separate from legacy reports."""

import json
import re
import sqlite3
import threading
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from .models import utc_now

_JOBS_WITH_RECEIPTS = """
    SELECT j.*, r.usage, coalesce(r.status, 'not_sent') AS request_status,
           EXISTS(SELECT 1 FROM job_checkpoints c WHERE c.job_id=j.id) AS has_checkpoint
    FROM jobs j LEFT JOIN usage_receipts r ON r.job_id=j.id
"""


class WorkbenchStore:
    """Use short transactions so background work never holds a database lock."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "workbench.db"
        self.documents = self.directory / "manuals"
        self._export_lock = threading.RLock()
        if self.path.exists():
            with closing(sqlite3.connect(self.path)) as existing:
                upgraded = existing.execute("SELECT 1 FROM sqlite_master WHERE name='job_submissions'").fetchone()
                if not upgraded:
                    backup_dir = self.directory / "backups"
                    backup_dir.mkdir(exist_ok=True)
                    backup = backup_dir / ("workbench-before-v5-" + uuid4().hex[:12] + ".db")
                    with closing(sqlite3.connect(backup)) as destination:
                        existing.backup(destination)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
                    progress INTEGER NOT NULL, message TEXT NOT NULL,
                    result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS jobs_recent ON jobs(created_at DESC,id DESC);
                CREATE TABLE IF NOT EXISTS manuals (
                    id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, project_name TEXT NOT NULL,
                    markdown TEXT NOT NULL, character_count INTEGER NOT NULL,
                    auto_exported INTEGER NOT NULL, mode TEXT NOT NULL,
                    usage TEXT NOT NULL, limitations TEXT NOT NULL, created_at TEXT NOT NULL,
                    export_status TEXT NOT NULL DEFAULT 'not_required',
                    export_error TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS manuals_revision ON manuals(revision_id, created_at);
                CREATE TABLE IF NOT EXISTS usage_receipts (
                    job_id TEXT PRIMARY KEY, status TEXT NOT NULL, usage TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS receipt_calendar (
                    job_id TEXT PRIMARY KEY, instant TEXT, model TEXT);
                CREATE INDEX IF NOT EXISTS receipt_time ON receipt_calendar(instant);
                CREATE INDEX IF NOT EXISTS receipt_model ON receipt_calendar(model);
                CREATE TRIGGER IF NOT EXISTS receipt_added AFTER INSERT ON usage_receipts BEGIN
                    INSERT OR REPLACE INTO receipt_calendar(job_id) VALUES(NEW.job_id);
                END;
                CREATE TRIGGER IF NOT EXISTS receipt_changed AFTER UPDATE ON usage_receipts BEGIN
                    DELETE FROM receipt_calendar WHERE job_id=OLD.job_id;
                    INSERT OR REPLACE INTO receipt_calendar(job_id) VALUES(NEW.job_id);
                END;
                CREATE TRIGGER IF NOT EXISTS receipt_removed AFTER DELETE ON usage_receipts BEGIN
                    DELETE FROM receipt_calendar WHERE job_id=OLD.job_id;
                END;
                INSERT OR IGNORE INTO receipt_calendar(job_id) SELECT job_id FROM usage_receipts
                    LIMIT CASE WHEN EXISTS(SELECT 1 FROM receipt_calendar) THEN 0 ELSE -1 END;
                CREATE TABLE IF NOT EXISTS job_submissions (
                    request_id TEXT PRIMARY KEY, kind TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    job_id TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS job_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
                    stage TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS job_events_owner ON job_events(job_id,sequence);
                CREATE TABLE IF NOT EXISTS job_checkpoints (
                    job_id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS manual_parts (
                    id TEXT PRIMARY KEY, manual_id TEXT NOT NULL, position INTEGER NOT NULL,
                    title TEXT NOT NULL, markdown TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS manual_parts_parent ON manual_parts(manual_id,position);
                CREATE TABLE IF NOT EXISTS preferences (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS fishing_save (
                    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, state TEXT NOT NULL);
                INSERT OR IGNORE INTO fishing_save VALUES(1, 0, '{"biteAt":null,"records":{},"lastCatch":null}');
            """)
            # Additive migration preserves existing manuals and their immutable text.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(manuals)")}
            if not {"export_status", "export_error"}.issubset(columns):
                db.execute("BEGIN")
            if "export_status" not in columns:
                db.execute("ALTER TABLE manuals ADD COLUMN export_status TEXT NOT NULL DEFAULT 'not_required'")
                db.execute("UPDATE manuals SET export_status=CASE WHEN auto_exported=1 THEN 'saved' "
                           "WHEN character_count>5000 THEN 'failed' ELSE 'not_required' END")
            if "export_error" not in columns:
                db.execute("ALTER TABLE manuals ADD COLUMN export_error TEXT NOT NULL DEFAULT ''")
                db.execute("UPDATE manuals SET export_error=? WHERE export_status='failed'",
                           ("正文已保存，自动导出尚未完成；可下载正文或重试导出。",))

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection]:
        """Always close SQLite connections, including failed transactions."""
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def recover_jobs(self) -> None:
        """Mark interrupted work honestly; never silently repeat charged calls."""
        with self.connect() as db:
            # Old releases retained the full second copy even after publication.
            # Failed and interrupted jobs must keep their only recovery copy.
            db.execute("""
                DELETE FROM job_checkpoints WHERE kind='review_result' AND EXISTS (
                    SELECT 1 FROM jobs WHERE id=job_checkpoints.job_id AND status='succeeded'
                    AND kind='review' AND CASE WHEN json_valid(result)
                        THEN json_extract(result,'$.review_id') IS NOT NULL END
                )
            """)
            for row in db.execute("SELECT id FROM jobs WHERE status IN ('queued','running')"):
                db.execute("INSERT INTO job_events(job_id,stage,message,created_at) VALUES(?,?,?,?)",
                           (row['id'], 'interrupted', '运行已中断；保存的阶段与用量回执保留。', utc_now()))
            db.execute("UPDATE jobs SET status='interrupted',message=?,error=?,updated_at=? "
                       "WHERE status IN ('queued','running')",
                       ("上次运行已中断，请检查结果后手动重新开始。",
                        "如果中断发生在模型请求期间，请先核对平台用量。", utc_now()))

    def create_job(self, kind: str) -> str:
        """Queue one durable task and return an opaque ID."""
        return self.reserve_job(kind)[0]

    @staticmethod
    def _request_key(request_id: str | None, fingerprint: str | None) -> None:
        if request_id is not None and (not isinstance(request_id, str)
                or not re.fullmatch(r'[A-Za-z0-9_.:-]{8,100}', request_id)
                or not isinstance(fingerprint, str) or not re.fullmatch(r'[a-f0-9]{64}', fingerprint)):
            raise ValueError('提交标识无效，请重新提交。')

    def find_submission(self, kind: str, request_id: str | None, fingerprint: str | None) -> str | None:
        """A repeated client request resolves to the original durable task."""
        self._request_key(request_id, fingerprint)
        if request_id is None:
            return None
        with self.connect() as db:
            row = db.execute('SELECT * FROM job_submissions WHERE request_id=?', (request_id,)).fetchone()
        if row and (row['kind'] != kind or row['fingerprint'] != fingerprint):
            raise ValueError('同一个提交标识不能用于不同内容，请重新发起任务。')
        return row['job_id'] if row else None

    def reserve_job(self, kind: str, request_id: str | None = None,
                    fingerprint: str | None = None) -> tuple[str, bool]:
        """Atomically reserve a task and its optional idempotency key."""
        self._request_key(request_id, fingerprint)
        identifier, now = uuid4().hex, utc_now()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if request_id:
                row = db.execute('SELECT * FROM job_submissions WHERE request_id=?', (request_id,)).fetchone()
                if row:
                    if row['kind'] != kind or row['fingerprint'] != fingerprint:
                        raise ValueError('同一个提交标识不能用于不同内容，请重新发起任务。')
                    return row['job_id'], False
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)",
                       (identifier, kind, "queued", 0, "等待处理", None, None, now, now))
            if request_id:
                db.execute('INSERT INTO job_submissions VALUES(?,?,?,?)',
                           (request_id, kind, fingerprint, identifier))
            db.execute('INSERT INTO job_events(job_id,stage,message,created_at) VALUES(?,?,?,?)',
                       (identifier, 'queued', '等待处理', now))
        return identifier, True

    def record_stage(self, identifier: str, stage: str, message: str) -> None:
        """Persist bounded progress labels, never raw source or exception payloads."""
        allowed = {'queued', 'started', 'analyzing', 'prepared', 'request_submitted', 'response_received',
                   'result_ready', 'saving_report', 'report_saved', 'complete', 'failed', 'cancelled',
                   'interrupted', 'recovering'}
        if stage not in allowed or not isinstance(message, str) or len(message) > 1000:
            raise ValueError('任务阶段无效。')
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM jobs WHERE id=?', (identifier,)).fetchone():
                raise ValueError('任务不存在。')
            db.execute('INSERT INTO job_events(job_id,stage,message,created_at) VALUES(?,?,?,?)',
                       (identifier, stage, message, utc_now()))

    def save_checkpoint(self, identifier: str, kind: str, payload: dict) -> None:
        """Keep completed review output so persistence can resume without an API retry."""
        if kind != 'review_result' or not isinstance(payload, dict):
            raise ValueError('恢复记录格式无效。')
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if len(raw.encode('utf-8')) > 4 * 1024 * 1024:
            raise ValueError('审查结果超过恢复记录上限。')
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM jobs WHERE id=?', (identifier,)).fetchone():
                raise ValueError('任务不存在。')
            db.execute('INSERT INTO job_checkpoints VALUES(?,?,?,?) ON CONFLICT(job_id) DO UPDATE '
                       'SET kind=excluded.kind,payload=excluded.payload,created_at=excluded.created_at',
                       (identifier, kind, raw, utc_now()))

    def get_checkpoint(self, identifier: str) -> dict | None:
        """Return local output only; no credentials or request replay instructions exist here."""
        with self.connect() as db:
            row = db.execute('SELECT kind,payload FROM job_checkpoints WHERE job_id=?', (identifier,)).fetchone()
        return {'kind': row['kind'], 'payload': json.loads(row['payload'])} if row else None

    def delete_project_job_content(self, project_id: str, revision_ids: list[str]) -> None:
        """Remove Git diffs and recoverable report content when their project is deleted."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""
                CREATE TEMP TABLE removed_jobs AS
                WITH versions AS (SELECT value FROM json_each(?))
                SELECT job_id FROM job_checkpoints WHERE kind='review_result'
                    AND json_extract(payload,'$.revision_id') IN versions
                UNION SELECT id FROM jobs WHERE result IS NOT NULL AND (
                    json_extract(result,'$.project_id')=? OR json_extract(result,'$.revision_id') IN versions
                    OR json_extract(result,'$.target_revision_id') IN versions
                    OR json_extract(result,'$.base_revision_id') IN versions)
            """, (json.dumps(revision_ids), project_id))
            db.execute('DELETE FROM job_checkpoints WHERE job_id IN removed_jobs')
            db.execute('UPDATE jobs SET result=?,error=NULL,message=?,updated_at=? WHERE id IN removed_jobs',
                       (json.dumps({'project_deleted': True}), '关联项目已删除，源码和报告恢复内容已清理。', utc_now()))

    @staticmethod
    def _job_details(db: sqlite3.Connection, item: dict, events: list[dict] | None = None) -> dict:
        checkpoint = item.pop('has_checkpoint')
        item['result'] = json.loads(item['result']) if item['result'] else None
        if item['usage'] is not None:
            item['usage'] = json.loads(item['usage'])
        if events is None:
            events = [dict(event) for event in db.execute(
                'SELECT stage,message,created_at FROM job_events WHERE job_id=? '
                'ORDER BY sequence DESC LIMIT 64', (item['id'],))]
        item['events'] = events[::-1]
        item['stage'] = item['events'][-1]['stage'] if item['events'] else item['status']
        item['recovery_action'] = (None if (item.get('result') or {}).get('project_deleted') else
                                   'save_review' if checkpoint and item['status'] in {'failed', 'interrupted'}
                                   else 'inspect_request' if item['status'] in {'failed', 'interrupted'}
                                   and item.get('request_status') != 'not_sent' else None)
        return item

    def update_job(self, identifier: str, status: str, progress: int, message: str,
                   result: dict | None = None, error: str | None = None) -> None:
        """Persist a bounded, safe state update without source or credentials."""
        if status not in {"queued", "running", "succeeded", "failed", "interrupted", "cancelled"}:
            raise ValueError("未知任务状态。")
        with self.connect() as db:
            db.execute("UPDATE jobs SET status=?,progress=?,message=?,result=?,error=?,updated_at=? WHERE id=?",
                       (status, min(100, max(0, progress)), message,
                        json.dumps(result, ensure_ascii=False) if result is not None else None,
                        error, utc_now(), identifier))
            if status == 'succeeded' and result and result.get('review_id'):
                db.execute("DELETE FROM job_checkpoints WHERE job_id=? AND kind='review_result'", (identifier,))

    def get_job(self, identifier: str) -> dict:
        """Load one task for UI polling."""
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute(_JOBS_WITH_RECEIPTS + "WHERE j.id=?", (identifier,)).fetchone()
            if row is None:
                raise ValueError("任务不存在。")
            return self._job_details(db, dict(row))

    def record_usage(self, identifier: str, status: str, usage: dict) -> None:
        """Preserve billing facts independently of Markdown rendering or export."""
        from .usage_chart import calendar_entry
        raw, updated = json.dumps(usage, ensure_ascii=False), utc_now()
        summary = calendar_entry(status, usage if len(raw.encode('utf-8')) <= 16384 else {}, updated)
        with self.connect() as db:
            db.execute("INSERT INTO usage_receipts VALUES(?,?,?,?) ON CONFLICT(job_id) DO UPDATE "
                       "SET status=excluded.status,usage=excluded.usage,updated_at=excluded.updated_at",
                       (identifier, status, raw, updated))
            db.execute("UPDATE receipt_calendar SET instant=?,model=? WHERE job_id=?", (*summary, identifier))
        stage = 'request_submitted' if status == 'submitted' else 'response_received'
        self.record_stage(identifier, stage, '模型请求已发送；中断后不会自动重发。' if status == 'submitted'
                          else '模型请求状态与实际用量（或未知状态）已记录。')

    def list_jobs(self, limit: int = 50) -> list[dict]:
        """Expose bounded durable task history, including interrupted call receipts."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("任务查询数量必须为 1 到 100。")
        with self.connect() as db:
            db.execute("BEGIN")
            rows = db.execute(_JOBS_WITH_RECEIPTS + "ORDER BY j.created_at DESC,j.id DESC LIMIT ?", (limit,)).fetchall()
            events = {row["id"]: [] for row in rows}
            for event in db.execute("""
                SELECT job_id,stage,message,created_at FROM (
                    SELECT *, row_number() OVER (PARTITION BY job_id ORDER BY sequence DESC) AS n
                    FROM job_events WHERE job_id IN (SELECT value FROM json_each(?))
                ) WHERE n<=64 ORDER BY job_id,n
            """, (json.dumps(list(events)),)):
                details = dict(event)
                events[details.pop('job_id')].append(details)
            return [self._job_details(db, dict(row), events[row['id']]) for row in rows]

    def job_summaries(self) -> list[dict]:
        """List task labels for the activity view. Fetch receipts and events only on selection."""
        with self.connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT id,created_at,kind,status,message FROM jobs ORDER BY created_at DESC,id DESC LIMIT 50
            """)]

    def project_jobs(self, project_id: str, revision_ids: list[str]) -> list[dict]:
        """Limit after checking both ownership fields. Unattributed jobs stay out of the project."""
        with self.connect() as db:
            rows = db.execute("""
                WITH candidates AS (
                    SELECT id,created_at,kind,status,
                        NULLIF(json_extract(result,'$.project_id'),'') AS owner,
                        coalesce(NULLIF(json_extract(result,'$.revision_id'),''),
                                 NULLIF(json_extract(result,'$.target_revision_id'),'')) AS revision,
                        coalesce(NULLIF(json_extract(result,'$.path'),''),json_extract(result,'$.entry_path'),'') AS path
                    FROM jobs WHERE result IS NOT NULL AND json_valid(result)
                )
                SELECT created_at,kind,status,path FROM candidates
                WHERE (owner IS NOT NULL OR revision IS NOT NULL) AND (owner IS NULL OR owner=?)
                  AND (revision IS NULL OR revision IN (SELECT value FROM json_each(?)))
                ORDER BY created_at DESC,id DESC LIMIT 50
            """, (project_id, json.dumps(revision_ids)))
            return [dict(row) for row in rows]

    def save_manual(self, revision_id: str, project_name: str, markdown: str,
                    mode: str, usage: dict, limitations: list[str], parts: list[dict] | None = None) -> dict:
        """Commit the complete report before attempting an optional file export."""
        from .manual import count_characters
        if not markdown.strip() or len(markdown) > 2_000_000:
            raise ValueError("说明书为空或超过 200 万字符限制，请分模块生成。")
        identifier = uuid4().hex
        parts = parts or []
        if (len(parts) > 1000 or sum(len(p['markdown']) for p in parts) > 20_000_000
                or any(len(p['markdown']) > 1_600_000 for p in parts)):
            raise ValueError("分卷说明超出容量，请选择更小范围。")
        count = count_characters(markdown)
        automatic = count > 5000
        with self.connect() as db:
            db.execute("INSERT INTO manuals (id,revision_id,project_name,markdown,character_count,"
                       "auto_exported,mode,usage,limitations,created_at,export_status,export_error) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (identifier, revision_id, project_name, markdown, count, 0,
                        mode, json.dumps(usage, ensure_ascii=False),
                        json.dumps(limitations, ensure_ascii=False), utc_now(),
                        "failed" if automatic else "not_required",
                        "正文已保存，自动导出尚未完成；可下载正文或重试导出。" if automatic else ""))
            db.executemany("INSERT INTO manual_parts VALUES(?,?,?,?,?)", [
                (uuid4().hex, identifier, position, part['title'], part['markdown'])
                for position, part in enumerate(parts)])
        if automatic:
            return self.export_manual(identifier)
        return self.get_manual(identifier)

    def export_manual(self, identifier: str) -> dict:
        """Retry only the Markdown write from SQLite; never call a model or rerender."""
        with self._export_lock:
            return self._export_manual(identifier)

    def _export_manual(self, identifier: str) -> dict:
        """Serialize file writes so an older failed attempt cannot hide a newer success."""
        manual = self.get_manual(identifier)
        if manual["character_count"] <= 5000:
            return manual
        target = self.document_path(identifier)
        temporary = target.with_suffix(f".{uuid4().hex}.tmp")
        status, error = "saved", ""
        try:
            self.documents.mkdir(parents=True, exist_ok=True)
            temporary.write_text(manual["markdown"], encoding="utf-8")
            temporary.replace(target)
        except (OSError, UnicodeError):
            # File-system error messages may contain private paths; store a safe explanation.
            status = "failed"
            error = "自动导出失败，正文和用量已保存在数据库；请检查文件占用、目录权限或磁盘空间后重试，也可直接下载。"
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass  # Cleanup failure must not discard an already committed report.
        with self.connect() as db:
            db.execute("UPDATE manuals SET auto_exported=?,export_status=?,export_error=? WHERE id=?",
                       (int(status == "saved"), status, error, identifier))
        return self.get_manual(identifier)

    def document_path(self, identifier: str) -> Path:
        """Only generated hex identifiers may become filenames."""
        if not isinstance(identifier, str) or len(identifier) != 32 or any(c not in "0123456789abcdef" for c in identifier):
            raise ValueError("无效的说明书编号。")
        return self.documents / f"代码说明书_{identifier}.md"

    def get_manual(self, identifier: str) -> dict[str, Any]:
        """Return stored Markdown together with its real generation metadata."""
        self.document_path(identifier)
        with self.connect() as db:
            row = db.execute("SELECT * FROM manuals WHERE id=?", (identifier,)).fetchone()
            parts = db.execute("SELECT id,title,length(markdown) AS character_count FROM manual_parts "
                               "WHERE manual_id=? ORDER BY position", (identifier,)).fetchall()
        if row is None:
            raise ValueError("说明书不存在。")
        result = dict(row)
        result["usage"] = json.loads(result["usage"])
        result["limitations"] = json.loads(result["limitations"])
        result["auto_exported"] = bool(result["auto_exported"])
        result["download_url"] = f"/api/manuals/{identifier}/download"
        result["document_path"] = str(self.document_path(identifier)) if result["auto_exported"] else None
        result["parts"] = [{**dict(p), "download_url": f"/api/manuals/{identifier}/parts/{p['id']}"} for p in parts]
        result["bundle_download_url"] = f"/api/manuals/{identifier}/bundle" if parts else None
        return result

    def manual_part(self, identifier: str, part_id: str) -> dict:
        """Require the volume to belong to the requested immutable report."""
        self.get_manual(identifier)
        with self.connect() as db:
            part = db.execute("SELECT * FROM manual_parts WHERE manual_id=? AND id=?",
                              (identifier, part_id)).fetchone()
        if part is None:
            raise ValueError("分卷不存在。")
        return dict(part)

    def manual_bundle(self, identifier: str) -> bytes:
        """Create an in-memory portable ZIP with numbered safe filenames."""
        import io
        import zipfile
        manual = self.get_manual(identifier)
        with self.connect() as db:
            parts = db.execute("SELECT title,markdown FROM manual_parts WHERE manual_id=? ORDER BY position",
                               (identifier,)).fetchall()
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('00-概览.md', manual['markdown'])
            for i, part in enumerate(parts, 1):
                archive.writestr(f'{i:03d}-详细说明.md', '# ' + part['title'] + '\n\n' + part['markdown'])
        return stream.getvalue()

    def get_preferences(self) -> dict:
        """Return only local non-secret display and budget preferences."""
        with self.connect() as db:
            row = db.execute("SELECT value FROM preferences WHERE id=1").fetchone()
        return json.loads(row['value']) if row else {}

    def fishing_save(self, revision: int | None = None, state: dict | None = None) -> dict:
        """Read the local pond, or replace the version the player last saw."""
        with self.connect() as db:
            conflict = False
            if revision is not None:
                updated = db.execute("UPDATE fishing_save SET state=?, revision=revision+1 WHERE id=1 AND revision=?",
                                     (json.dumps(state, ensure_ascii=False), revision))
                conflict = updated.rowcount == 0
            row = db.execute("SELECT revision, state FROM fishing_save WHERE id=1").fetchone()
            return {"revision": row["revision"], "state": json.loads(row["state"]), "conflict": conflict}

    def save_preferences(self, preferences: dict) -> dict:
        """Store already validated non-secret preferences, preserving earlier fields."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM preferences WHERE id=1").fetchone()
            merged = {**(json.loads(row['value']) if row else {}), **preferences}
            db.execute("INSERT INTO preferences VALUES(1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                       (json.dumps(merged, ensure_ascii=False),))
        return merged

    def list_manuals(self, revision_id: str) -> list[dict]:
        """List recent manuals without sending the full prose repeatedly."""
        with self.connect() as db:
            rows = db.execute("SELECT id,revision_id,project_name,character_count,auto_exported,mode,created_at,"
                              "export_status,export_error "
                              "FROM manuals WHERE revision_id=? ORDER BY created_at DESC LIMIT 100",
                              (revision_id,)).fetchall()
        return [dict(row) for row in rows]

    def delete_revision_manuals(self, revision_ids: list[str]) -> None:
        """Remove only files belonging to explicitly deleted project revisions."""
        with self.connect() as db:
            ids = [row[0] for revision in revision_ids
                   for row in db.execute("SELECT id FROM manuals WHERE revision_id=?", (revision,))]
        try:
            for identifier in ids:
                self.document_path(identifier).unlink(missing_ok=True)
        except OSError:
            # Keep database identities so a locked Windows file can be retried.
            raise ValueError("说明书文件正在被其他程序占用，项目尚未删除；请关闭文档后重试。") from None
        with self.connect() as db:
            db.executemany("DELETE FROM manual_parts WHERE manual_id=?", [(identifier,) for identifier in ids])
            db.executemany("DELETE FROM manuals WHERE revision_id=?", [(revision,) for revision in revision_ids])
