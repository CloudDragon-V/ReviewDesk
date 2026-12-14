"""OpenAI Batch for independent Responses prompts. No local files or automatic retries.

https://developers.openai.com/api/docs/guides/batch
https://developers.openai.com/api/reference/resources/batches/methods/create
https://developers.openai.com/api/reference/resources/files/methods/create
"""

import http.client
import io
import json
import re
import secrets
import urllib.error
import urllib.request
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal

from . import openai_api as oa
from .api import ApiError, _NoRedirect
from .context import estimate_tokens, redact_secrets
from .model_catalog import is_candidate

MAX_REQUESTS = 500
MAX_PROMPT_CHARS = 16_000
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_RESULT_BYTES = 32 * 1024 * 1024
FILE_LIFETIME = 7 * 24 * 3600
ENDPOINT = '/v1/responses'
TERMINAL = frozenset({'completed', 'failed', 'expired', 'cancelled'})
_STATES = TERMINAL | {'validating', 'in_progress', 'finalizing', 'cancelling'}
_STEP = Decimal('0.00000001')
_MISSING = '该请求没有结果，可能未执行或结果已过期。请核对平台用量。'


def _price(model: str, prompt: int, output: int, *, hit=0, writes=0, peak=False) -> dict:
    if model not in oa.PRICES:
        return {'estimated_cost_usd': None, 'estimated_cost_cny': None}
    # The Batch tier applies 50% of the standard token prices. Never halve rounded receipts.
    usd = oa.estimate_cost_usd(model, prompt, output, hit, cache_write=writes, peak=peak) / 2
    return {'estimated_cost_usd': str(usd.quantize(_STEP)),
            'estimated_cost_cny': str((usd * oa.BUDGET_USD_TO_CNY).quantize(_STEP))}


def _encode(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def _prepare(model: str, prompts: list[str], max_output_tokens: int) -> tuple[bytes, dict]:
    if not is_candidate('openai', model):
        raise ValueError('请选择 OpenAI 文本模型。')
    if not isinstance(prompts, list) or not 1 <= len(prompts) <= MAX_REQUESTS:
        raise ValueError(f'每个批次请输入 1 至 {MAX_REQUESTS} 条独立提示。')
    if type(max_output_tokens) is not int or not 64 <= max_output_tokens <= 8192:
        raise ValueError('单条输出上限需为 64 至 8192 个 Token。')
    stream = io.BytesIO()
    estimated = 0
    for number, prompt in enumerate(prompts, 1):
        if (not isinstance(prompt, str) or not prompt.strip() or '\x00' in prompt
                or len(prompt) > MAX_PROMPT_CHARS):
            raise ValueError(f'第 {number} 条提示为空、包含空字符或超过 {MAX_PROMPT_CHARS} 字符。')
        if redact_secrets(prompt) != prompt:
            raise ValueError(f'第 {number} 条提示可能包含密钥等敏感配置，请移除后再提交。')
        body = oa.response_payload('', prompt, model, max_output_tokens)
        body.pop('instructions')
        body.pop('service_tier')  # Batch determines the processing tier.
        if model == 'gpt-6.3-astra':
            body['reasoning'] = {'effort': 'low'}
        try:
            estimated += estimate_tokens(prompt)
            stream.write(_encode({'custom_id': f'request-{number}', 'method': 'POST', 'url': ENDPOINT, 'body': body}))
        except UnicodeError:
            raise ValueError(f'第 {number} 条提示包含无效 Unicode。') from None
        stream.write(b'\n')
        if stream.tell() > MAX_INPUT_BYTES:
            raise ValueError('批次文件超过 4 MiB，请拆分后提交。')
    return stream.getvalue(), {
        'model': model, 'total': len(prompts), 'estimated_input_tokens': estimated,
        'max_output_tokens': max_output_tokens, 'input_bytes': stream.tell(),
        **_price(model, estimated, max_output_tokens * len(prompts), peak=True),
    }


def preview(model: str, prompts: list[str], max_output_tokens: int = 2048) -> dict:
    """Validate offline. Estimate from prompt byte counts and the full output allowance."""
    return _prepare(model, prompts, max_output_tokens)[1]


def _multipart(raw: bytes, filename: str) -> tuple[bytes, str]:
    boundary = 'ReviewDesk' + secrets.token_hex(20)
    parts = []
    for name, value in (('purpose', 'batch'), ('expires_after[anchor]', 'created_at'),
                        ('expires_after[seconds]', str(FILE_LIFETIME))):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n')
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 'Content-Type: application/jsonl\r\n\r\n')
    return (''.join(parts).encode() + raw + f'\r\n--{boundary}--\r\n'.encode(),
            'multipart/form-data; boundary=' + boundary)


class _Rejected(ApiError):
    """Explicit HTTP rejection. Timeouts and ambiguous replies cannot trigger deletion."""


def _identifier(value: object, prefix: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(prefix + r'[-_][A-Za-z0-9_-]{1,128}', value):
        raise ApiError('format', 'OpenAI 批次或文件标识无效。')
    return value


def _json(raw: bytes) -> dict:
    def fields(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    try:
        row = json.loads(raw.decode('utf-8'), object_pairs_hook=fields)
        if isinstance(row, dict):
            return row
    except (UnicodeError, ValueError, RecursionError):
        pass
    raise ApiError('format', 'OpenAI 批处理响应不是有效的 JSON 对象。')


class _Client(oa.OpenAIClient):
    """Reuse OpenAI key validation; accept multipart uploads and bounded JSONL downloads."""

    def send(self, method: str, path: str, data: bytes | None = None, mime: str = 'application/json',
             *, limit: int = 2_000_000) -> bytes:
        request = urllib.request.Request(oa.BASE_URL + path, data=data, method=method,
                                         headers={'Content-Type': mime, 'User-Agent': 'ReviewDesk'})
        request.add_unredirected_header('Authorization', 'Bearer ' + self._key)
        try:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=60) as response:
                raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ApiError('format', '批处理响应超出本机读取上限，请在 OpenAI 平台查看。')
            return raw
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(oa.MAX_ERROR_BODY_BYTES + 1)
            except (OSError, http.client.HTTPException, AttributeError, ValueError):
                body = b''
            finally:
                exc.close()
            error = oa.http_error(exc.code, body)
            if exc.code in (400, 401, 403, 404, 405, 413, 415, 422, 429):
                raise _Rejected(error.kind, str(error)) from None
            raise error from None
        except (OSError, http.client.HTTPException, ValueError):
            raise ApiError('network', 'OpenAI 批处理连接中断或超时，请检查网络并在平台核对状态。') from None

    def info(self, data: dict, expected: str = '') -> dict:
        identifier = _identifier(data.get('id'), 'batch')
        state = data.get('status')
        metadata, counts = data.get('metadata') or {}, data.get('request_counts') or {}
        if ((expected and identifier != expected) or not isinstance(state, str) or state not in _STATES
                or data.get('endpoint', ENDPOINT) != ENDPOINT or data.get('object', 'batch') != 'batch'
                or not isinstance(metadata, dict) or not isinstance(counts, dict)):
            raise ApiError('format', 'OpenAI 返回的批次与请求不符或状态异常。')
        model = metadata.get('model') or data.get('model') or ''
        if model and (not is_candidate('openai', model) or self._key in model or redact_secrets(model) != model):
            raise ApiError('format', '批次中的模型标识无效。')
        total, done, failed = (counts.get(k, 0) for k in ('total', 'completed', 'failed'))
        if not all(type(n) is int and 0 <= n <= 50_000 for n in (total, done, failed)):
            raise ApiError('format', '批次请求数量无效。')
        count = metadata.get('count')
        if not total and isinstance(count, str) and re.fullmatch('[1-9][0-9]{0,4}', count):
            total = int(count)
        if total < done + failed:
            raise ApiError('format', '批次完成数字与总数不一致。')
        files = {k: _identifier(data[k], 'file') if data.get(k) else None
                 for k in ('input_file_id', 'output_file_id', 'error_file_id')}
        if any(self._key in item for item in [identifier, *files.values()] if item):
            raise ApiError('format', '批次标识包含敏感值。')
        message = {
            'failed': '批次校验或处理失败，请在 OpenAI 平台检查模型权限、格式和配额。',
            'cancelled': '已取消，已完成部分仍可能计费。',
            'cancelling': '正在取消，可能需要 10 分钟，已完成部分仍可能计费。',
            'expired': '批次已过期，可以读取已完成的结果，已完成部分仍可能计费。',
        }.get(state, '')
        return {'id': identifier, 'status': state, 'model': model, 'total': total, 'completed': done,
                'failed': failed, 'message': message, **files}

    def lookup(self, batch_id: str) -> dict:
        batch_id = _identifier(batch_id, 'batch')
        return self.info(_json(self.send('GET', '/batches/' + batch_id)), batch_id)


def submit(api_key: str, model: str, prompts: list[str], max_output_tokens: int = 2048) -> dict:
    """Upload a fresh input file then create one paid job. Do not retry ambiguous outcomes."""
    client = _Client(api_key)
    raw, summary = _prepare(model, prompts, max_output_tokens)
    if any(client._key in p for p in prompts):
        raise ValueError('提示中包含当前 API 密钥，已阻止上传。')
    filename = 'reviewdesk-' + secrets.token_hex(12) + '.jsonl'
    upload = _json(client.send('POST', '/files', *_multipart(raw, filename)))
    file_id = _identifier(upload.get('id'), 'file')
    if (upload.get('purpose', 'batch') != 'batch' or upload.get('filename', filename) != filename
            or upload.get('status') == 'error' or client._key in file_id):
        raise ApiError('format', '批处理输入文件上传结果异常，未提交批次。')
    metadata = {'source': 'ReviewDesk', 'model': model, 'count': str(summary['total'])}
    payload = {'input_file_id': file_id, 'endpoint': ENDPOINT, 'completion_window': '24h',
               'output_expires_after': {'anchor': 'created_at', 'seconds': FILE_LIFETIME}, 'metadata': metadata}
    try:
        created = _json(client.send('POST', '/batches', _encode(payload)))
        if created.get('input_file_id', file_id) != file_id:
            raise ApiError('format', '返回的批次输入文件与本次上传不匹配。')
        return client.info({**created, 'input_file_id': file_id, 'metadata': metadata})
    except _Rejected as exc:
        # Only the upload returned by this call is eligible, never a retained batch's files.
        try:
            deleted = _json(client.send('DELETE', '/files/' + file_id))
            removed = deleted.get('id') == file_id and deleted.get('deleted') is True
        except ApiError:
            removed = False
        note = '已删除本次上传文件。' if removed else '本次上传文件可能留在平台，已设置 7 天过期。'
        raise ApiError(exc.kind, str(exc) + note) from None
    except ApiError as exc:
        raise ApiError(exc.kind, f'{exc} 批次提交结果不确定，请先在平台核对，避免重复计费。') from None


def status(api_key: str, batch_id: str) -> dict:
    """Read current state without submitting another request to the model."""
    return _Client(api_key).lookup(batch_id)


def cancel(api_key: str, batch_id: str) -> dict:
    """Request cancellation. A cancelling batch may still finish some items."""
    client = _Client(api_key)
    batch_id = _identifier(batch_id, 'batch')
    return client.info(_json(client.send('POST', f'/batches/{batch_id}/cancel', b'')), batch_id)


def _usage(body: dict, model: str) -> dict:
    receipt = oa.parse_usage(body.get('usage'), model)
    usage = asdict(receipt)
    if receipt.actual:
        usage.update(_price(model, receipt.prompt_tokens, receipt.completion_tokens,
                            hit=receipt.cache_hit_tokens, writes=receipt.cache_write_tokens))
        usage['note'] = 'OpenAI Batch 返回用量，费用按标准档的 50% 估算。' if model in oa.PRICES else '已有用量，单价未知。'
    else:
        usage.update(estimated_cost_usd=None, estimated_cost_cny=None)
    created = body.get('created_at')
    if type(created) is int and 1_577_836_800 <= created < 4_102_444_800:
        usage['recorded_at'] = datetime.fromtimestamp(created, UTC).isoformat()
    usage['service_tier'] = 'batch'
    return usage


def _answer(body: dict) -> tuple[str, str]:
    if body.get('status') != 'completed' or body.get('error'):
        return '', '响应未完成或失败，请检查输出上限与平台用量。'
    parts = []
    if isinstance(body.get('output'), list):
        for item in body['output']:
            if not isinstance(item, dict) or item.get('type') != 'message':
                continue
            if item.get('status', 'completed') != 'completed' or not isinstance(item.get('content'), list):
                return '', '消息未完成或格式无效。'
            for part in item['content']:
                if not isinstance(part, dict):
                    return '', '消息内容格式无效。'
                if part.get('type') == 'refusal':
                    return '', '模型拒绝了这条请求。'
                if part.get('type') == 'output_text':
                    if not isinstance(part.get('text'), str):
                        return '', '消息内容格式无效。'
                    parts.append(part['text'])
    text = ''.join(parts)
    try:
        text.encode()
    except UnicodeError:
        return '', '回复包含无效字符。'
    return (text, '') if text.strip() else ('', '模型没有返回有效文本。')


def _result(client: _Client, identifier: str, row: dict | None, model: str) -> dict:
    response = row.get('response') if row else None
    code = response.get('status_code') if isinstance(response, dict) else None
    body = response.get('body') if isinstance(response, dict) else None
    body = body if isinstance(body, dict) else {}
    reported = body.get('model')
    if (not model and isinstance(reported, str) and is_candidate('openai', reported) and client._key not in reported
            and redact_secrets(reported) == reported):
        model = reported
    text, error = '', _MISSING
    if row and row.get('error') is not None:
        error = '该条请求执行失败，可能已取消或过期。'
    elif type(code) is int and code == 200:
        text, error = _answer(body)
    elif type(code) is int and 400 <= code < 600:
        error = str(oa.http_error(code))
    elif row:
        error = '单条响应格式无效。'
    text = redact_secrets(text.replace(client._key, '[REDACTED]'))
    return {'custom_id': identifier, 'ok': not error, 'text': text, 'error': error,
            'usage': _usage(body, model)}


def results(api_key: str, batch_id: str) -> list[dict]:
    """Merge successful and failed JSONL files by custom_id, including cancelled/expired gaps."""
    client = _Client(api_key)
    info = client.lookup(batch_id)
    if info['status'] not in TERMINAL:
        raise ValueError('批次尚未结束，请稍后刷新。')
    if not 1 <= info['total'] <= MAX_REQUESTS:
        raise ValueError(info['message'] or '批次没有请求或超过本地读取上限。')
    requested = [f'request-{i}' for i in range(1, info['total'] + 1)]
    records = {}
    for field in ('output_file_id', 'error_file_id'):
        if not (file_id := info[field]):
            continue
        raw = client.send('GET', '/files/' + file_id + '/content', limit=MAX_RESULT_BYTES)
        for line in io.BytesIO(raw):
            if not line.strip():
                continue
            if len(line) > 1_048_576:
                raise ApiError('format', '单条批次结果超过 1 MiB，请在平台查看。')
            row = _json(line)
            identifier = row.get('custom_id')
            if not isinstance(identifier, str) or identifier not in requested or identifier in records:
                raise ApiError('format', '返回的请求编号重复或与工作台批次不匹配。')
            records[identifier] = _result(client, identifier, row, info['model'])
    return [records.get(i) or _result(client, i, None, info['model']) for i in requested]
