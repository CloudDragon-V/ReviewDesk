"""Bounded local production metadata; immutable records reference source snapshots."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .models import utc_now

MAX_RECORD_BYTES = 2 * 1024 * 1024


def bounded_json(value: object, maximum: int = MAX_RECORD_BYTES) -> str:
    """Reject non-JSON values, nonfinite measurements, and oversized input."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        size = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise ValueError("数据必须是有限、有效的 JSON。") from None
    if size > maximum:
        raise ValueError(f"记录超过 {maximum // 1024} KiB 大小限制。")
    return encoded


class ProductionStore:
    """Store specifications, fixed Git scopes, and externally supplied evidence."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                raise ValueError("生产记录版本过新，请使用新版软件。")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS production_records (
                    id TEXT NOT NULL, project_id TEXT NOT NULL, revision_id TEXT,
                    kind TEXT NOT NULL, created_at TEXT NOT NULL, data_json TEXT NOT NULL,
                    PRIMARY KEY(project_id,kind,id));
                CREATE INDEX IF NOT EXISTS production_by_revision
                    ON production_records(revision_id,kind,created_at);
                PRAGMA user_version=1;
            """)

    @contextmanager
    def connection(self):
        """Use short transactions without retaining Windows file handles."""
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, kind: str, project_id: str, data: dict, *,
             revision_id: str | None = None, identifier: str | None = None) -> dict:
        """Publish one immutable record; duplicate specification content is reused."""
        item = {**data, "id": identifier or uuid4().hex, "project_id": project_id,
                "created_at": utc_now()}
        if revision_id is not None:
            item["revision_id"] = revision_id
        encoded = bounded_json(item)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT data_json FROM production_records WHERE project_id=? AND kind=? AND id=?",
                                  (project_id, kind, item["id"])).fetchone()
            if existing:
                return json.loads(existing[0])
            db.execute("INSERT INTO production_records VALUES(?,?,?,?,?,?)",
                       (item["id"], project_id, revision_id, kind, item["created_at"], encoded))
        return item

    def get(self, kind: str, identifier: str, *, project_id: str | None = None) -> dict:
        """Resolve a record, optionally enforcing its owning project."""
        if (not isinstance(identifier, str) or not 1 <= len(identifier) <= 200
                or any(ord(c) < 32 for c in identifier)):
            raise ValueError("记录 ID 无效。")
        query = "SELECT data_json FROM production_records WHERE kind=? AND id=?"
        args = [kind, identifier]
        if project_id is not None:
            query += " AND project_id=?"
            args.append(project_id)
        with self.connection() as db:
            rows = db.execute(query, args).fetchall()
        if len(rows) != 1:
            raise ValueError("记录不存在、已删除，或不属于所选项目。")
        return json.loads(rows[0][0])

    def list(self, kind: str, *, project_id: str | None = None,
             revision_id: str | None = None) -> list[dict]:
        """List bounded recent records for an already validated owner."""
        query, args = "SELECT data_json FROM production_records WHERE kind=?", [kind]
        if project_id is not None:
            query += " AND project_id=?"
            args.append(project_id)
        if revision_id is not None:
            query += " AND revision_id=?"
            args.append(revision_id)
        query += " ORDER BY created_at DESC,rowid DESC LIMIT 200"
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute(query, args)]

    def delete_project(self, project_id: str) -> None:
        """Delete only metadata owned by this project; never touch a repository."""
        with self.connection() as db:
            db.execute("DELETE FROM production_records WHERE project_id=?", (project_id,))
