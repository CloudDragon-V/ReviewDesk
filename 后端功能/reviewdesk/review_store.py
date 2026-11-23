"""Revision-linked review reports and atomic finding triage, using short connections."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .models import ReviewResult
from .models import utc_now
from .production_store import bounded_json


class ReviewStore:
    """Persist reports separately from immutable source snapshots and manuals."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # sqlite backup includes committed WAL pages; copying only the .db does not.
        if self.path.exists():
            with self.connection() as existing:
                version = existing.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1, 2):
                    raise ValueError("审查记录版本过新，请使用新版软件。")
                has_reviews = existing.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reviews'").fetchone()
                backup_path = self.path.with_name(self.path.name + ".v1-backup.sqlite")
                if has_reviews and version < 2 and not backup_path.exists():
                    backup = sqlite3.connect(backup_path)
                    try:
                        existing.backup(backup)
                    finally:
                        backup.close()
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reviews (
                    id TEXT PRIMARY KEY, revision_id TEXT NOT NULL,
                    created_at TEXT NOT NULL, report_json TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS reviews_by_revision ON reviews(revision_id, created_at);
                CREATE TABLE IF NOT EXISTS review_tasks (
                    task_id TEXT PRIMARY KEY, review_id TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS verification_events (
                    id TEXT PRIMARY KEY, review_id TEXT NOT NULL, finding_index INTEGER NOT NULL,
                    created_at TEXT NOT NULL, event_json TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS verification_by_review ON verification_events(review_id,created_at);
                PRAGMA user_version=2;
            """)

    @contextmanager
    def connection(self):
        """Close each connection even when validation or persistence fails."""
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _decode(row) -> dict:
        if row is None:
            raise ValueError("该审查报告不存在或已删除。")
        return {"id": row["id"], "revision_id": row["revision_id"],
                "report": json.loads(row["report_json"])}

    def save(self, revision_id: str, report: ReviewResult, *, task_id: str | None = None) -> dict:
        """Publish a complete local or assisted report in one transaction."""
        identifier = uuid4().hex
        if task_id is not None and (not isinstance(task_id, str) or not 1 <= len(task_id) <= 200):
            raise ValueError("任务标识无效。")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if task_id is not None:
                row = db.execute("SELECT r.* FROM review_tasks t JOIN reviews r ON r.id=t.review_id WHERE t.task_id=?",
                                 (task_id,)).fetchone()
                if row is not None:
                    if row["revision_id"] != revision_id:
                        raise ValueError("同一任务不能保存到其他源码版本。")
                    return self._decode(row)
            db.execute("INSERT INTO reviews VALUES(?,?,?,?)",
                       (identifier, revision_id, report.created_at,
                        json.dumps(report.to_dict(), ensure_ascii=False, allow_nan=False)))
            if task_id is not None:
                db.execute("INSERT INTO review_tasks VALUES(?,?)", (task_id, identifier))
        return {"id": identifier, "revision_id": revision_id, "report": report.to_dict()}

    def get(self, identifier: str) -> dict:
        """Read report content with triage statuses as last saved."""
        with self.connection() as db:
            return self._decode(db.execute("SELECT * FROM reviews WHERE id=?", (identifier,)).fetchone())

    def list(self, revision_id: str) -> list[dict]:
        """Return recent report summaries without downloading every finding."""
        with self.connection() as db:
            rows = db.execute("SELECT * FROM reviews WHERE revision_id=? ORDER BY created_at DESC,rowid DESC LIMIT 100",
                              (revision_id,)).fetchall()
        results = []
        for row in rows:
            item = self._decode(row)
            report = item.pop("report")
            item.update(project_name=report["project_name"], created_at=report["created_at"],
                        mode=report["mode"], finding_count=len(report["findings"]), usage=report["usage"])
            results.append(item)
        return results

    def update_finding(self, identifier: str, index: int, status: str, judgment_note: str | None = None) -> dict:
        """Serialize triage updates so concurrent clicks cannot overwrite each other."""
        if status not in {"new", "accepted", "ignored"}:
            raise ValueError("问题状态仅支持 new、accepted、ignored。")
        if type(index) is not int or index < 0:
            raise ValueError("问题序号无效。")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            item = self._decode(db.execute("SELECT * FROM reviews WHERE id=?", (identifier,)).fetchone())
            if index >= len(item["report"]["findings"]):
                raise ValueError("问题序号超出报告范围。")
            finding = item["report"]["findings"][index]
            finding["status"] = status
            if judgment_note is not None:
                finding["judgment_note"] = judgment_note.strip()
            db.execute("UPDATE reviews SET report_json=? WHERE id=?",
                       (json.dumps(item["report"], ensure_ascii=False, allow_nan=False), identifier))
        return item

    def delete_revisions(self, revision_ids: list[str]) -> None:
        """Remove reports when their owning project is deleted."""
        with self.connection() as db:
            db.executemany("DELETE FROM verification_events WHERE review_id IN (SELECT id FROM reviews WHERE revision_id=?)",
                           [(item,) for item in revision_ids])
            db.executemany("DELETE FROM review_tasks WHERE review_id IN (SELECT id FROM reviews WHERE revision_id=?)",
                           [(item,) for item in revision_ids])
            db.executemany("DELETE FROM reviews WHERE revision_id=?", [(item,) for item in revision_ids])

    def update_verification(self, identifier: str, index: int, record: dict, *,
                            expected_event_id: str | None = None) -> dict:
        """Compare the last event and atomically append; stale judgments cannot overwrite it."""
        if type(index) is not int or index < 0:
            raise ValueError("问题序号无效。")
        if record.get("verification_status") not in {"unverified", "supported", "refuted", "inconclusive"}:
            raise ValueError("核查状态无效。")
        if record.get("method") not in {"human_review", "user_test", "user_benchmark"}:
            raise ValueError("核查方法无效。")
        if expected_event_id is not None and (not isinstance(expected_event_id, str)
                                             or not re.fullmatch(r"[0-9a-f]{32}", expected_event_id)):
            raise ValueError("核查事件标识无效，请刷新报告后重试。")
        bounded_json(record, 65536)
        event = {**record, "id": uuid4().hex, "review_id": identifier,
                 "finding_index": index, "created_at": utc_now(), "origin": "human"}
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            item = self._decode(db.execute("SELECT * FROM reviews WHERE id=?", (identifier,)).fetchone())
            if index >= len(item["report"]["findings"]):
                raise ValueError("问题序号超出报告范围。")
            finding = item["report"]["findings"][index]
            current = finding.get("verification_record")
            latest = db.execute("SELECT id FROM verification_events WHERE review_id=? AND finding_index=? ORDER BY rowid DESC LIMIT 1",
                                (identifier, index)).fetchone()
            current_id = latest[0] if latest else current.get("id") if isinstance(current, dict) else None
            if (current and current_id is None) or expected_event_id != current_id:
                raise ValueError("核查记录已改变或缺少当前事件标识，请刷新报告、查看最新判断后重新提交；本次没有覆盖已有结论。")
            event["previous_event_id"] = current_id
            finding["verification_status"] = record["verification_status"]
            finding["verification_record"] = event
            db.execute("INSERT INTO verification_events VALUES(?,?,?,?,?)",
                       (event["id"], identifier, index, event["created_at"], bounded_json(event)))
            db.execute("UPDATE reviews SET report_json=? WHERE id=?",
                       (json.dumps(item["report"], ensure_ascii=False, allow_nan=False), identifier))
        return {**item, "verification_event": event}

    def list_verification_events(self, identifier: str) -> list[dict]:
        """Return the bounded event history, including previous and withdrawn judgments."""
        self.get(identifier)
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT event_json FROM verification_events WHERE review_id=? ORDER BY created_at DESC,rowid DESC LIMIT 500",
                (identifier,))]
