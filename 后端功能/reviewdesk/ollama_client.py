"""Bounded, loopback-only Ollama transport. No discovery, pulls, proxies or redirects."""

import http.client
import json
import math
import re

from .api import ApiError
from .models import Usage

PRICING = {'provider': 'ollama', 'provider_label': 'Ollama', 'price_source': '',
           'price_checked_at': '', 'pricing_note': '本机运行，不产生云端 API 费用。'}
_LIMITS = {'/api/tags': (5, 1_000_000), '/api/chat': (120, 2_000_000), '/api/embed': (30, 4_000_000)}
_MODEL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9][a-zA-Z0-9_.-]*)*(?::[a-zA-Z0-9][a-zA-Z0-9_.-]*)?')


def validate_model(name: str) -> None:
    """Validate the name offline; membership is checked only on explicit model use."""
    if (not isinstance(name, str) or len(name) > 128 or not _MODEL.fullmatch(name)
            or 'cloud' in name.casefold() or '..' in name):
        raise ValueError('请选择已安装的本地 Ollama 模型，不支持云端模型。')


def _request(path: str, payload=None) -> dict:
    timeout, limit = _LIMITS[path]
    connection = http.client.HTTPConnection('127.0.0.1', 11434, timeout=timeout)
    try:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode() if payload is not None else None
        if body and len(body) > 512_000:
            raise ApiError('size', '本机模型请求过大，请缩减上下文。')
        connection.request('POST' if body else 'GET', path, body, {'Content-Type': 'application/json'})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ApiError('http', '本机 Ollama 请求失败，请检查模型类型和本机服务状态。')
            data = response.read(limit + 1)
            if len(data) > limit:
                raise ApiError('size', '本机 Ollama 返回内容超过容量限制。')
        result = json.loads(data.decode())
        if not isinstance(result, dict) or 'error' in result:
            raise ValueError()
        return result
    except (OSError, http.client.HTTPException):
        raise ApiError('connection', '本机 Ollama 未启动、未响应或已超时，请检查 127.0.0.1:11434。') from None
    except (ValueError, RecursionError):
        raise ApiError('format', '本机 Ollama 返回格式无效。') from None
    finally:
        connection.close()


def _remote(item: dict) -> bool:
    return any(item.get(key) for key in ('remote_host', 'remote_model', 'remote', 'cloud', 'is_cloud'))


def list_models() -> dict:
    """Only expose unambiguous, locally installed tags without remote metadata."""
    rows = _request('/api/tags').get('models')
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ApiError('format', '本机模型列表格式无效或过长。')
    allowed, blocked = set(), set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get('name') or row.get('model')
        try:
            validate_model(name)
        except ValueError:
            continue
        details = row.get('details', {})
        if (row.get('model', name) != name or not isinstance(details, dict)
                or _remote(row) or _remote(details) or row.get('size', 1) == 0):
            blocked.add(name)
        else:
            allowed.add(name)
    return {'models': sorted(allowed - blocked)}


def _installed(model: str) -> None:
    validate_model(model)
    if model not in list_models()['models']:
        raise ApiError('model', '未找到该本地模型，已停止请求。请刷新本机模型列表。')


def usage(model: str, reply=None) -> Usage:
    """Only mark token counts as measured if both counters were supplied."""
    data = reply or {}
    counts = [data.get(k) for k in ('prompt_eval_count', 'eval_count')]
    actual = all(type(n) is int and 0 <= n <= 100_000_000 for n in counts)
    return Usage(model=model, provider='ollama', price_source='', price_checked_at='',
                 estimated_cost_usd='0', pricing_note=PRICING['pricing_note'], actual=actual,
                 prompt_tokens=counts[0] if actual else 0, completion_tokens=counts[1] if actual else 0,
                 note='本机 Ollama 返回用量。' if actual else '本机 Ollama 没有完整用量回执。')


def complete(model: str, instructions: str, context: str, output_tokens: int) -> tuple[dict, Usage]:
    """Ask the selected local model for one complete JSON proposal."""
    _installed(model)
    reply = _request('/api/chat', {'model': model, 'stream': False, 'format': 'json',
                     'options': {'num_predict': output_tokens, 'temperature': 0},
                     'messages': [{'role': 'system', 'content': instructions}, {'role': 'user', 'content': context}]})
    receipt = usage(model, reply)
    try:
        if (reply.get('done') is not True or reply.get('done_reason', 'stop') != 'stop'
                or reply.get('model', model) != model or _remote(reply)):
            raise ValueError()
        content = reply['message']['content']
        if not isinstance(content, str):
            raise TypeError()
        proposal = json.loads(content)
        if not isinstance(proposal, dict) or not isinstance(proposal.get('edits'), list):
            raise TypeError()
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ApiError('format', '本机模型没有返回完整的 JSON 修改提案，已停止生成。', receipt) from None
    return proposal, receipt


def embed(model: str, texts: list[str]) -> list[list[float]]:
    """Normalize validated vectors for cosine comparison, without silent truncation."""
    if not 1 <= len(texts) <= 49 or any(len(text) > 1200 for text in texts):
        raise ValueError('本机向量检索输入超出限制。')
    _installed(model)
    vectors = []
    for start in range(0, len(texts), 16):
        batch = texts[start:start + 16]
        data = _request('/api/embed', {'model': model, 'input': batch, 'truncate': False})
        rows = data.get('embeddings')
        if (not isinstance(rows, list) or len(rows) != len(batch) or _remote(data)
                or data.get('model', model) != model):
            raise ApiError('format', '本机模型返回的向量数量或模型标识不正确。')
        for row in rows:
            if (not isinstance(row, list) or not 1 <= len(row) <= 8192
                    or (vectors and len(row) != len(vectors[0]))
                    or any(type(v) not in (int, float) or not -1e30 <= v <= 1e30 for v in row)):
                raise ApiError('format', '本机模型返回的向量维数或数值不正确。')
            norm = math.hypot(*row)
            if not norm:
                raise ApiError('format', '本机模型返回了零向量。')
            vectors.append([v / norm for v in row])
    return vectors
