"""Read a project's dated activity directly from its existing local records."""

import json

from .lab_evidence import journal_step

_PAGE = """
    WITH owned AS (
        SELECT id, created_at, file_count FROM knowledge.revisions WHERE project_id = :project
    ), activity(id, source, record_id, revision_id, created_at, file_count) AS (
        SELECT 'revision:' || id, 'revision', id, id, created_at, file_count FROM owned
        UNION ALL
        SELECT 'review:' || r.id, 'review', r.id, o.id, r.created_at, NULL
            FROM owned o JOIN reports.reviews r ON r.revision_id = o.id
        UNION ALL
        SELECT 'verification:' || v.id, 'verification', v.id, o.id, v.created_at, NULL
            FROM owned o JOIN reports.reviews r ON r.revision_id = o.id
            JOIN reports.verification_events v ON v.review_id = r.id
        UNION ALL
        SELECT 'evidence:' || p.id, 'evidence', p.id, o.id, p.created_at, NULL
            FROM owned o JOIN production.production_records p ON p.revision_id = o.id
            WHERE p.project_id = :project AND p.kind = 'evidence'
    )
    SELECT * FROM activity
    WHERE :before_at IS NULL OR (created_at, id) < (:before_at, :before_id)
    ORDER BY created_at DESC, id DESC LIMIT :page_size
"""


def _revision_jobs(db, project_id, rows):
    revisions = [row["revision_id"] for row in rows if row["source"] == "revision"]
    if not revisions:
        return {}
    markers = ",".join("?" for _ in revisions)
    # A repeated import or an unchanged editor save can point at the same revision.
    # Only the job that actually created it describes how it entered the journal.
    return {job["revision_id"]: dict(job) for job in db.execute(f"""
        SELECT id AS job_id, kind, json_extract(result, '$.revision_id') AS revision_id,
               json_extract(result, '$.path') AS path, json_array_length(result, '$.added_paths') AS added_count,
               json_array_length(result, '$.removed_paths') AS removed_count,
               json_extract(result, '$.changed_paths') AS changed_paths
        FROM jobs WHERE kind IN ('import', 'refresh', 'edit', 'generation_apply', 'create_project') AND status = 'succeeded'
            AND json_extract(result, '$.created') = 1 AND json_extract(result, '$.project_id') = ?
            AND json_extract(result, '$.revision_id') IN ({markers})
    """, [project_id, *revisions])}


def _generation_records(db, project_id, rows):
    """Read committed generation provenance even if task history was removed."""
    revisions = [row['revision_id'] for row in rows if row['source'] == 'revision']
    if not revisions:
        return {}
    markers = ','.join('?' for _ in revisions)
    records = db.execute(f"""
        SELECT id, json_extract(program_json, '$.generation') AS generation
        FROM knowledge.revisions WHERE project_id = ? AND id IN ({markers})
    """, [project_id, *revisions]).fetchall()
    return {row['id']: json.loads(row['generation']) for row in records if row['generation']}


def _revision(row, jobs, generations):
    job = jobs.get(row["revision_id"], {})
    count = row["file_count"]
    kind = job.get("kind", "revision")
    generation = generations.get(row['revision_id'])
    if isinstance(generation, dict):
        changed_paths = generation.get('changed_paths')
        if changed_paths is None and job.get('changed_paths'):
            changed_paths = json.loads(job['changed_paths'])
        result = {'kind': 'generation', 'title': '应用需求生成', 'detail': generation.get('summary', ''),
                  'file_count': count, 'source_revision_id': generation.get('source_revision_id'),
                  'requirement_count': generation.get('requirement_count', 0),
                  'changed_paths': changed_paths,
                  'requirements': generation.get('requirements', []),
                  'model': generation.get('model', ''), 'mode': generation.get('mode', ''),
                  'checked': generation.get('checked', '')}
        if job:
            result['job_id'] = job['job_id']
        return result
    title = {"edit": "保存代码文件", "import": "导入代码", "refresh": "重新扫描代码",
             "revision": "建立代码版本", "generation_apply": "应用需求生成", "create_project": "创建空白项目"}[kind]
    if job.get("added_count"):
        title = f"添加 {job['added_count']} 个文件"
    elif job.get("removed_count"):
        kind = "remove"
        title = "删除项目文件"
    detail = f"{count} 个文件"
    result = {"kind": "import" if kind == "refresh" else kind, "title": title,
              "detail": detail, "file_count": count}
    if job:
        result["job_id"] = job["job_id"]
    if job.get("path"):
        result.update(path=job["path"], detail=f"{job['path']} · {detail}")
    return result


def _review(db, identifier):
    row = db.execute("""
        SELECT json_extract(report_json, '$.mode') AS mode,
               json_extract(report_json, '$.usage.model') AS model,
               json_array_length(report_json, '$.findings') AS finding_count,
               t.task_id AS job_id
        FROM reports.reviews r LEFT JOIN reports.review_tasks t ON t.review_id = r.id
        WHERE r.id = ?
    """, (identifier,)).fetchone()
    mode, model, count = row["mode"], row["model"] or "", row["finding_count"]
    title = {"local": "本地审查报告", "hybrid": "AI 审查报告", "partial": "部分完成的审查报告"}.get(mode, "审查报告")
    detail = " · ".join(part for part in (model, f"{count} 个问题") if part)
    return {"review_id": identifier, "title": title, "detail": detail, "mode": mode,
            "model": model, "finding_count": count, "job_id": row["job_id"]}


def _evidence(db, project_id, identifier):
    row = db.execute("""
        SELECT json_extract(data_json, '$.kind') AS evidence_kind,
               json_extract(data_json, '$.summary') AS summary,
               json_extract(data_json, '$.status') AS status,
               json_extract(data_json, '$.match_status') AS match_status,
               json_extract(data_json, '$.metrics.run_id') AS run_id,
               json_extract(data_json, '$.metrics.lab_events') AS steps,
               json_type(data_json, '$.metrics.lab_events') AS steps_type
        FROM production.production_records WHERE project_id = ? AND kind = 'evidence' AND id = ?
    """, (project_id, identifier)).fetchone()
    steps = json.loads(row["steps"]) if row["steps_type"] == "array" else []
    lab_events = [step for event in steps if (step := journal_step(event)) is not None]
    labels = {"test": "导入测试结果", "benchmark": "导入基准测量", "profile": "导入性能分析"}
    return {"evidence_id": identifier, "title": "导入工厂实验" if lab_events else labels.get(row["evidence_kind"], "导入运行证据"),
            "detail": row["summary"] or "", "evidence_kind": row["evidence_kind"], "status": row["status"],
            "match_status": row["match_status"], "run_id": row["run_id"], "lab_events": lab_events}


def _verification(db, identifier):
    row = db.execute("SELECT review_id, finding_index, event_json FROM reports.verification_events WHERE id = ?",
                     (identifier,)).fetchone()
    event = json.loads(row["event_json"])
    status = event["verification_status"]
    label = {"unverified": "尚未核查", "supported": "已有支持证据", "refuted": "已有反驳证据", "inconclusive": "证据不足"}[status]
    return {"review_id": row["review_id"], "finding_index": row["finding_index"],
            "verification_status": status, "evidence_ids": event.get("evidence_ids", []),
            "title": f"核查问题 {row['finding_index'] + 1} · {label}", "detail": event.get("note", "")}


def read_project_journal(workspace, project_id: str, limit: int = 50, cursor: str | None = None) -> dict:
    """Read one newest-first page with stable ties, loading details only for that page."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("每页可读取 1 至 100 条日记。")
    before_at = before_id = None
    if cursor is not None:
        parts = cursor.split("|")
        if len(parts) != 3 or parts[0] != project_id or not parts[1] or not parts[2] or len(cursor) > 512:
            raise ValueError("日记分页位置无效，请刷新日记。")
        _, before_at, before_id = parts

    with workspace.store.connect() as db:
        db.execute("ATTACH DATABASE ? AS knowledge", (str(workspace.knowledge.path),))
        db.execute("ATTACH DATABASE ? AS reports", (str(workspace._review_store().path),))
        db.execute("ATTACH DATABASE ? AS production", (str(workspace._production_store().path),))
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM knowledge.projects WHERE id = ?", (project_id,)).fetchone():
            raise ValueError("该项目不存在或已删除。")
        rows = db.execute(_PAGE, {"project": project_id, "before_at": before_at,
                                  "before_id": before_id, "page_size": limit + 1}).fetchall()
        page = rows[:limit]
        jobs = _revision_jobs(db, project_id, page)
        generations = _generation_records(db, project_id, page)
        events = []
        for row in page:
            source, identifier = row["source"], row["record_id"]
            if source == "revision":
                details = _revision(row, jobs, generations)
            elif source == "review":
                details = _review(db, identifier)
            elif source == "evidence":
                details = _evidence(db, project_id, identifier)
            else:
                details = _verification(db, identifier)
            events.append({"id": row["id"], "kind": source, "created_at": row["created_at"],
                           "revision_id": row["revision_id"], **details})
    next_cursor = None
    if len(rows) > limit:
        next_cursor = f"{project_id}|{page[-1]['created_at']}|{page[-1]['id']}"
    return {"project_id": project_id, "events": events, "next_cursor": next_cursor}
