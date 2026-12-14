"""Local project settings and a bounded view of successfully applied requirements."""

import json
import sqlite3

from .context import redact_secrets


FIELD_LIMIT = 2000
HISTORY_LIMIT = 20
PROMPT_ITEMS = 3
PROMPT_TEXT = 400


def record_applied(connection: sqlite3.Connection, project_id: str, revision_id: str,
                   created_at: str, audit: dict) -> None:
    """Index a generation batch inside the same transaction as its revision."""
    texts = [redact_secrets(item['text']) for item in audit['requirements'][:HISTORY_LIMIT]]
    paths = [redact_secrets(path) for path in audit['changed_paths']]
    connection.execute('INSERT INTO applied_requirements VALUES (?,?,?,?,?)', (
        revision_id, project_id, created_at, json.dumps(texts, ensure_ascii=False),
        json.dumps(paths, ensure_ascii=False)))
    # Full immutable audits stay in the version snapshots. Bound the secondary index.
    connection.execute('''DELETE FROM applied_requirements WHERE rowid IN (
        SELECT rowid FROM applied_requirements WHERE project_id=?
        ORDER BY created_at DESC,rowid DESC LIMIT -1 OFFSET ?)''', (project_id, HISTORY_LIMIT))


def _settings(connection, revision_id):
    row = connection.execute('''SELECT r.project_id, m.requirements, m.conventions, m.enabled, m.version
        FROM revisions r JOIN index_batches b ON b.revision_id=r.id
        LEFT JOIN project_memory m ON m.project_id=r.project_id WHERE r.id=?''', (revision_id,)).fetchone()
    if row is None:
        raise ValueError('该代码版本不存在或已删除，请重新选择项目版本。')
    return row['project_id'], {'revision_id': revision_id, 'requirements': row['requirements'] or '',
        'conventions': row['conventions'] or '', 'enabled': bool(row['enabled']), 'version': row['version'] or 0}


def _history(connection, project_id, limit):
    rows = connection.execute('''SELECT revision_id,created_at,texts_json,paths_json FROM applied_requirements
        WHERE project_id=? ORDER BY created_at DESC,rowid DESC LIMIT ?''', (project_id, limit))
    items = []
    for row in rows:
        paths = json.loads(row['paths_json'])
        for text in json.loads(row['texts_json']):
            items.append({'revision_id': row['revision_id'], 'created_at': row['created_at'],
                          'text': text, 'paths': paths})
            if len(items) == limit:
                return items
    return items


def get_memory(workspace, revision_id: str) -> dict:
    """Read only this project's settings and recent applied requests in one snapshot."""
    with workspace.knowledge._connection() as connection:
        project_id, settings = _settings(connection, revision_id)
        return {**settings, 'history': _history(connection, project_id, HISTORY_LIMIT)}


def save_memory(workspace, *, revision_id: str, requirements: str, conventions: str,
                enabled: bool, version: int) -> dict:
    """Update only the latest revision's project, rejecting stale writes from other windows."""
    if type(enabled) is not bool or type(version) is not int or version < 0:
        raise ValueError('请核对项目记忆的启用状态和版本。')
    keys = [workspace.key(provider) for provider in ('deepseek', 'openai')]

    def clean(value):
        if not isinstance(value, str) or len(value) > FIELD_LIMIT or '\x00' in value:
            raise ValueError(f'项目记忆每项最多 {FIELD_LIMIT} 字，不允许空字符。')
        for key in keys:
            if key:
                value = value.replace(key, '<REDACTED>')
        value = redact_secrets(value.strip())
        if len(value) > FIELD_LIMIT:
            raise ValueError(f'脱敏后的项目记忆每项最多 {FIELD_LIMIT} 字。')
        return value

    requirements, conventions = clean(requirements), clean(conventions)
    with workspace.lock, workspace.knowledge._connection(write=True) as connection:
        project_id, settings = _settings(connection, revision_id)
        latest = connection.execute('''SELECT id FROM revisions WHERE project_id=?
            ORDER BY created_at DESC,rowid DESC LIMIT 1''', (project_id,)).fetchone()
        if latest['id'] != revision_id:
            raise ValueError('请打开项目最新版本后再保存项目记忆。')
        if version != settings['version']:
            raise ValueError('项目记忆已变化，请重新读取后再保存。')
        connection.execute('''INSERT INTO project_memory VALUES (?,?,?,?,?)
            ON CONFLICT(project_id) DO UPDATE SET requirements=excluded.requirements,
            conventions=excluded.conventions,enabled=excluded.enabled,version=excluded.version''',
            (project_id, requirements, conventions, enabled, version + 1))
        return {'revision_id': revision_id, 'requirements': requirements, 'conventions': conventions,
                'enabled': enabled, 'version': version + 1, 'history': _history(connection, project_id, HISTORY_LIMIT)}


def prompt_memory(workspace, revision_id: str) -> str:
    """Return only explicitly enabled context, never paths, version IDs or timestamps."""
    with workspace.knowledge._connection() as connection:
        project_id, settings = _settings(connection, revision_id)
        if not settings['enabled']:
            return ''
        previous = _history(connection, project_id, PROMPT_ITEMS)
    lines = [label + settings[field] for label, field in (
        ('项目业务要求：', 'requirements'), ('开发约定：', 'conventions')) if settings[field]]
    lines.extend('已应用需求：' + item['text'][:PROMPT_TEXT] for item in previous)
    return redact_secrets('\n'.join(lines))
