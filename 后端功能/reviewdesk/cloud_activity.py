"""Narrow native cloud entry point. Only explicit user text travels to the provider."""

import hashlib
from uuid import uuid4

from .context import redact_secrets


def check_text(work, values: list[str]) -> None:
    """Refuse inadvertent credential submission before constructing a provider request."""
    keys = [work.key(name) for name in ('openai', 'deepseek')]
    for value in values:
        if (not isinstance(value, str) or '\0' in value or any(k and k in value for k in keys)
                or value != redact_secrets(value)):
            raise ValueError('文本疑似包含密钥或敏感配置。请移除后再提交。')


def _record(work, kind: str, identifier: str, model: str, usage: dict | None, ok: bool = True) -> None:
    """One session or batch row owns one receipt even if the same output is queried repeatedly."""
    if not isinstance(usage, dict):
        usage = {}
    receipt = {key: usage[key] for key in ('prompt_tokens', 'completion_tokens', 'cache_hit_tokens',
               'cache_write_tokens', 'estimated_cost_cny', 'estimated_cost_usd', 'recorded_at') if key in usage}
    receipt.update(provider='openai', model=model, actual=usage.get('actual') is True)
    digest = hashlib.sha256(f'{kind}/{identifier}'.encode()).hexdigest()
    store = work.store
    job, created = store.reserve_job('cloud_' + kind, 'cloud.' + digest, digest)
    if not created and (kind != 'agent' or not receipt['actual']):
        return
    state = 'response_received' if ok else 'failed_with_usage' if receipt['actual'] else 'outcome_unknown'
    store.record_usage(job, state, receipt)
    title = {'agent': '智能体会话', 'decision': '决策', 'batch': '批处理子任务'}[kind]
    store.update_job(job, 'succeeded' if ok else 'failed', 100, title + ('已收到回复' if ok else '未完成'))


def request(work, service: str, operation: str, params: dict):
    """No automatic fallback, external action, local execution or resubmission."""
    key = work.key('openai')
    if not key:
        raise ValueError('请先在「模型与密钥」中选择 GPT 并配置 OpenAI 密钥。')
    if service == 'decision' and operation == 'submit':
        from . import openai_decisions as decisions
        kind, text, criteria, options = (params[k] for k in ('kind', 'text', 'criteria', 'options'))
        check_text(work, [text, criteria, *options])
        try:
            if kind == 'predicate':
                result = decisions.probability(key, text, criteria)
            elif kind == 'score':
                result = decisions.score(key, text, options, criteria)
            elif kind == 'choice':
                result = decisions.decide(key, text, options, criteria)
            else:
                raise ValueError('未知决策类型。')
        except (ValueError, RuntimeError) as exc:
            if isinstance(usage := getattr(exc, 'usage', None), dict):
                _record(work, service, uuid4().hex, decisions.MODEL, usage, False)
            raise
        _record(work, service, uuid4().hex, result['model'], result.get('usage'))
        return result
    if service == 'agent':
        from .hosted_agents import HostedAgents
        api = HostedAgents(key)
        if operation == 'submit':
            check_text(work, [params['text']])
            result = api.create(params['model'], params['text'])
        elif operation == 'status':
            result = api.retrieve(params['id'])
        elif operation == 'cancel':
            result = api.cancel(params['id'])
        elif operation == 'delete':
            return api.delete(params['id'])
        else:
            raise ValueError('未知智能体操作。')
        if operation in ('submit', 'status') and result.get('session_id') and result.get('terminal'):
            complete = result.get('turn_status') == 'completed' and result.get('status') == 'idle'
            _record(work, service, result['session_id'], result.get('model') or params.get('model', ''),
                    result.get('usage'), complete)
        return result
    if service == 'batch':
        from . import openai_batch as batch
        if operation == 'submit':
            check_text(work, params['prompts'])
            return batch.submit(key, params['model'], params['prompts'], params['limit'])
        if operation == 'status':
            return batch.status(key, params['id'])
        if operation == 'cancel':
            return batch.cancel(key, params['id'])
        if operation == 'results':
            rows = batch.results(key, params['id'])
            for row in rows:
                usage = row.get('usage') or {}
                _record(work, service, params['id'] + '/' + row['custom_id'],
                        usage.get('model') or params.get('model', ''), usage, row['ok'])
            return rows
    raise ValueError('请选择支持的模型工具。')
