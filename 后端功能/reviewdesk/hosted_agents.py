"""OpenAI Agents beta sessions. No local tools, uploads, credentials or automatic paid retries."""

import http.client
import json
import math
import re
import urllib.error
import urllib.request
from dataclasses import asdict
from datetime import UTC, datetime

from .api import ApiError, _NoRedirect
from .context import redact_secrets
from .model_catalog import discovered
from .openai_api import (
    BASE_URL,
    MAX_ERROR_BODY_BYTES,
    OpenAIClient,
    http_error,
    parse_usage,
)

# https://developers.openai.com/api/docs/guides/agents-api/configuration
AGENT_MODELS = ('gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-6.1-sol', 'gpt-6.1-terra',
                'gpt-6-astra', 'gpt-6-sol', 'gpt-6-luna')
DEFAULT_MODEL = AGENT_MODELS[0]
MAX_PROMPT_CHARS = 32_000
_SESSION = '/agents/sessions'
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,255}')
_MODEL = re.compile(r'gpt-[a-z0-9][a-z0-9.-]{0,91}')
_STATES = {
    'in_progress': '托管沙箱正在执行任务。',
    'idle': '会话空闲，尚未确认本轮是否完成。',
    'failed': '托管会话失败，请核对平台的运行记录。',
    'requires_action': '会话需要额外操作。工作台不会自动批准工具调用、登录或外部访问。',
    'budget_reached': '会话达到平台支出限制，已暂停。',
}
_TURNS = {
    'queued': '任务正在排队。',
    'in_progress': '主任务正在运行。',
    'waiting': '主任务正在等待外部输入。',
    'failed': '主任务执行失败，请核对平台的运行记录。',
    'cancelled': '主任务已取消。',
    'completed': '主任务已结束，请根据回复核对实际执行结果。',
}


def _invalid() -> ApiError:
    return ApiError('format', 'OpenAI 智能体返回的会话或任务数据不完整，请按会话 ID 重新查询。')


def _result(session_id: str, status: str, message: str, *, terminal: bool, model: str = '',
            usage=None) -> dict:
    # Session totals already include subagents. Never add turn totals or multiple poll results.
    receipt = asdict(parse_usage(usage, model))
    if not receipt['actual']:
        receipt.update(estimated_cost_cny='未知', estimated_cost_usd=None)
    receipt['note'] = '智能体会话累计 Token，价格估算未计沙箱等费用。' if receipt['actual'] else '会话用量未知。'
    return {'session_id': session_id, 'status': status, 'message': message, 'terminal': terminal,
            'model': model, 'turn_status': '', 'turn_id': '', 'output_text': '', 'usage': receipt}


class HostedAgents:
    """Single-turn hosted agent sessions, recoverable by ID across desktop restarts."""

    def __init__(self, api_key: str, timeout: float = 30):
        if (type(timeout) not in (float, int) or not 0 < timeout <= 120 or not math.isfinite(timeout)):
            raise ValueError('智能体请求超时须在 0 到 120 秒之间。')
        self._client = OpenAIClient(api_key, timeout)

    def _identifier(self, value) -> str:
        if (not isinstance(value, str) or not _ID.fullmatch(value) or self._client._key in value
                or redact_secrets(value) != value):
            raise ValueError('请提供有效的 OpenAI 智能体会话、任务或分页标识。')
        return value

    def _request(self, method: str, path: str, payload: dict | None = None, *, accepted=False) -> dict:
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(BASE_URL + _SESSION + path, data=body, method=method, headers={
            'Authorization': 'Bearer ' + self._client._key, 'OpenAI-Beta': 'agents=v1',
            'Content-Type': 'application/json', 'User-Agent': 'ReviewDesk'})
        try:
            if accepted:
                # The events endpoint acknowledges cancellation with an empty HTTP 202.
                with urllib.request.build_opener(_NoRedirect()).open(request, timeout=self._client.timeout) as reply:
                    if reply.status != 202:
                        raise _invalid()
                return {}
            return self._client._read_json_response(request, '智能体响应过大，请在平台核对会话。')
        except urllib.error.HTTPError as exc:
            try:
                data = exc.read(MAX_ERROR_BODY_BYTES + 1)
            except (OSError, http.client.HTTPException, AttributeError, ValueError):
                data = b''
            finally:
                exc.close()
            if exc.code == 409:
                raise ApiError('request', '会话仍在准备或运行，请稍后刷新，必要时先取消任务。') from None
            if exc.code == 404:
                raise ApiError('request', '找不到该智能体会话或当前项目无权访问。') from None
            raise http_error(exc.code, data) from None
        except (TimeoutError, urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            kind = 'timeout' if isinstance(getattr(exc, 'reason', exc), TimeoutError) else 'network'
            raise ApiError(kind, '智能体连接中断或超时，云端任务可能仍在执行。请先查询会话，避免重复提交。') from None
        except (ValueError, UnicodeError, RecursionError):
            raise _invalid() from None

    def _session(self, data: dict, *, expected: str = '', fallback_model: str = '') -> dict:
        session_id = self._identifier(data.get('id'))
        status = data.get('status')
        if (data.get('object') != 'agent.session' or expected and session_id != expected
                or not isinstance(status, str) or status not in _STATES):
            raise _invalid()
        agent = data.get('agent')
        model = agent.get('model') if isinstance(agent, dict) else fallback_model
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            model = ''
        result = _result(session_id, status, _STATES[status], model=model, usage=data.get('usage'),
                         terminal=status in ('failed', 'budget_reached', 'requires_action'))
        # Match the single-turn session to its original local calendar day on later retrievals.
        created = data.get('created_at')
        if type(created) is int and 1_577_836_800 <= created <= datetime.now(UTC).timestamp() + 86400:
            result['usage']['recorded_at'] = datetime.fromtimestamp(created, UTC).isoformat()
        return result

    def create(self, model: str, prompt: str) -> dict:
        """Start one asynchronous task. Acknowledgement alone does not mean execution succeeded."""
        if not isinstance(model, str) or not _MODEL.fullmatch(model) or (
                model not in AGENT_MODELS and not discovered('openai', model)):
            raise ValueError('请选择当前 OpenAI 项目可访问的智能体模型。')
        if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS or '\0' in prompt
                or self._client._key in prompt or redact_secrets(prompt) != prompt):
            raise ValueError('请输入 1 至 32000 字的任务，移除密钥和敏感配置后再提交。')
        try:
            prompt.encode('utf-8')
        except UnicodeError:
            raise ValueError('任务文本包含无效字符。') from None
        body = {'agent': {'model': model, 'instructions': '在托管沙箱中完成用户任务。用中文说明实际执行内容、输出和未完成事项。'},
                'environment': {'type': 'openai_hosted', 'container_size': 'small', 'network': {'access': 'disabled'}},
                'input': prompt, 'stream': False}
        return self._session(self._request('POST', '', body), fallback_model=model)

    def _rows(self, path: str):
        """Read latest-first bounded pages. Reject arbitrary URLs or repeated provider cursors."""
        after = ''
        for _ in range(4):
            page = self._request('GET', path + '?order=desc&limit=100' + ('&after=' + after if after else ''))
            data = page.get('data')
            if (not isinstance(data, list) or len(data) > 100 or any(not isinstance(row, dict) for row in data)
                    or type(page.get('has_more')) is not bool):
                raise _invalid()
            yield from data
            if not page['has_more']:
                return
            cursor = self._identifier(page.get('last_id'))
            if cursor == after or not data:
                raise _invalid()
            after = cursor
        raise ApiError('format', '会话记录超过本次检查范围，请在平台查看完整结果。')

    def _final_answer(self, base: str, turn_id: str) -> str:
        for item in self._rows(base + '/turns/' + turn_id + '/items'):
            if (item.get('type') != 'message' or item.get('role') != 'assistant'
                    or item.get('turn_id') != turn_id or item.get('status') != 'completed'
                    or item.get('phase') not in ('final_answer', None)):
                continue
            parts = item.get('content')
            if not isinstance(parts, list):
                raise _invalid()
            result = ''.join(p['text'] for p in parts if isinstance(p, dict) and p.get('type') == 'output_text'
                             and isinstance(p.get('text'), str))
            if result.strip():
                return redact_secrets(result.replace(self._client._key, '[REDACTED]'))
        return ''

    def retrieve(self, session_id: str) -> dict:
        """Poll a saved session, checking the latest root turn to distinguish idle from completed."""
        base = '/' + self._identifier(session_id)
        state = self._session(self._request('GET', base), expected=session_id)
        if state['status'] != 'idle':
            return state
        for turn in self._rows(base + '/turns'):
            if turn.get('subagent_id') is not None:
                continue
            outcome = turn.get('status')
            if (turn.get('session_id') != session_id or not isinstance(outcome, str)
                    or outcome not in _TURNS or 'subagent_id' not in turn):
                raise _invalid()
            turn_id = self._identifier(turn.get('id'))
            state.update(turn_id=turn_id, turn_status=outcome, message=_TURNS[outcome],
                         terminal=outcome in ('completed', 'cancelled', 'failed', 'waiting'))
            if outcome == 'completed':
                state['output_text'] = self._final_answer(base, turn_id)
                if not state['output_text']:
                    state['message'] = '主任务已结束，未找到最终文本回复，请稍后刷新或在平台查看。'
            break
        return state

    def cancel(self, session_id: str) -> dict:
        """Request cancellation of the active turn without deleting the session."""
        self._request('POST', '/' + self._identifier(session_id) + '/events',
                      {'events': [{'type': 'agent.session.input.cancel'}]}, accepted=True)
        return _result(session_id, 'cancelling', '取消请求已提交，等待云端确认。', terminal=False)

    def delete(self, session_id: str) -> dict:
        """Delete only the selected session after the UI has obtained explicit confirmation."""
        data = self._request('DELETE', '/' + self._identifier(session_id))
        if data.get('id') != session_id or data.get('object') != 'agent.session.deleted' or data.get('deleted') is not True:
            raise _invalid()
        return _result(session_id, 'deleted', '云端会话已删除，沙箱会在后台清理。', terminal=True)
