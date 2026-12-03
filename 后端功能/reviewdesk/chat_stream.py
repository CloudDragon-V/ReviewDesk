"""Stream text and usage from the two model APIs into the editor's NDJSON channel."""

import json
from collections.abc import AsyncIterator
from dataclasses import asdict
from datetime import UTC, datetime

import httpx

from . import api, openai_api
from .api import ApiError
from .context import ReplyRedactor
from .editor_chat import INSTRUCTIONS, MAX_REPLY_CHARS, EditorRequest
from .models import Usage


async def _sse_data(response: httpx.Response) -> AsyncIterator[str]:
    """Read complete SSE records, including split UTF-8 bytes and multi-line data."""
    pending = bytearray()
    fields = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > 2_000_000:
            raise ApiError("format", "模型响应超过大小限制。")
        pending.extend(chunk)
        lines = pending.split(b"\n")
        pending = lines.pop()
        for line in lines:
            line = line.removesuffix(b"\r")
            if line.startswith(b"data:"):
                fields.append(line[5:].removeprefix(b" "))
            elif not line and fields:
                yield b"\n".join(fields).decode("utf-8")
                fields.clear()


def _json_event(data: str) -> dict:
    event = json.loads(data)
    if not isinstance(event, dict):
        raise TypeError("invalid event")
    return event


async def _openai_http_error(response: httpx.Response) -> ApiError:
    """Read only enough error bytes for the shared, allowlisted diagnosis."""
    body = bytearray()
    try:
        async for chunk in response.aiter_bytes(chunk_size=4096):
            room = openai_api.MAX_ERROR_BODY_BYTES + 1 - len(body)
            body.extend(chunk[:room])
            if len(body) > openai_api.MAX_ERROR_BODY_BYTES:
                break
    except httpx.HTTPError:
        body.clear()
    return openai_api.http_error(response.status_code, bytes(body))


async def _openai_parts(response: httpx.Response, model: str) -> AsyncIterator[str | Usage]:
    async for data in _sse_data(response):
        event = _json_event(data)
        kind = event.get("type")
        if kind == "response.output_text.delta":
            yield event["delta"]
        elif kind == "response.refusal.delta":
            raise ApiError("refusal", "OpenAI 未接受这次请求，请调整内容。")
        elif kind in {"response.completed", "response.incomplete", "response.failed", "error"}:
            result = event.get("response") or {}
            usage = openai_api.parse_usage(result.get("usage"), model)
            if kind != "response.completed" or result.get("status") != "completed":
                raise ApiError("incomplete", "GPT 回复未完成，请调整范围后重试。", usage)
            yield usage
            return
    raise ApiError("network", "OpenAI 连接已中断，回复未接收完整。")


async def _deepseek_parts(response: httpx.Response, model: str, started: datetime) -> AsyncIterator[str | Usage]:
    usage_data, finish = None, None
    async for data in _sse_data(response):
        if data == "[DONE]":
            usage = api.parse_usage(usage_data, model, started)
            if finish != "stop":
                raise ApiError("incomplete", "DeepSeek 回复未完成，请缩小问题后再试。", usage)
            yield usage
            return
        event = _json_event(data)
        if "error" in event:
            raise ApiError("server", "DeepSeek 生成中断，请稍后重试。")
        if event.get("usage") is not None:
            usage_data = event["usage"]
        choices = event["choices"]
        if not isinstance(choices, list):
            raise TypeError("invalid choices")
        if choices:
            choice = choices[0]
            finish = choice.get("finish_reason") or finish
            delta = choice["delta"].get("content")
            if delta is not None:
                yield delta
    raise ApiError("network", "DeepSeek 连接已中断，回复未接收完整。")


def _line(kind: str, **fields) -> bytes:
    return (json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n").encode("utf-8")


async def stream_editor_reply(request: EditorRequest) -> AsyncIterator[bytes]:
    """Close the upstream HTTP stream on completion, failure or browser cancellation."""
    args = (INSTRUCTIONS, request.messages, request.model, request.output_tokens)
    if request.provider == "openai":
        label, url, timeout = "OpenAI", openai_api.BASE_URL + "/responses", 120
        payload = openai_api.response_payload(*args, stream=True)
    else:
        label, url, timeout = "DeepSeek", api.BASE_URL + "/chat/completions", 45
        payload = api.completion_payload(*args, stream=True)
    headers = {"Authorization": "Bearer " + request.key, "Accept": "text/event-stream"}
    redactor = ReplyRedactor(request.key)
    count, has_text = 0, False
    started = datetime.now(UTC)
    try:
        async with (
            httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client,
            client.stream("POST", url, json=payload, headers=headers) as response,
        ):
            status = response.status_code
            if status != 200:
                if request.provider == "openai":
                    raise await _openai_http_error(response)
                reason = {401: "请检查 API Key", 403: "请检查访问权限", 402: "请检查账户余额",
                          429: "请求受限，请稍后重试"}.get(status, "请检查模型配置或稍后重试")
                raise ApiError("request", f"{label} 请求失败（HTTP {status}），{reason}。")
            parts = (_openai_parts(response, request.model) if request.provider == "openai"
                     else _deepseek_parts(response, request.model, started))
            async for part in parts:
                if isinstance(part, Usage):
                    if not has_text:
                        raise ApiError("format", "模型返回了空回复，请重新提问。", part)
                    usage = part
                    break
                if not isinstance(part, str):
                    raise TypeError("invalid text")
                count += len(part)
                if count > MAX_REPLY_CHARS:
                    raise ApiError("format", "模型回复过长，请缩小问题后再试。")
                has_text = has_text or bool(part.strip())
                visible = redactor.feed(part)
                if visible:
                    yield _line("delta", text=visible)
        tail = redactor.feed("", final=True)
        if tail:
            yield _line("delta", text=tail)
        yield _line("done", model=request.model, provider=request.provider, usage=asdict(usage))
    except ApiError as exc:
        yield _line("error", message=str(exc), **({"usage": asdict(exc.usage)} if exc.usage else {}))
    except httpx.TimeoutException:
        yield _line("error", message=f"{label} 请求超时，请检查连接后重试。")
    except httpx.HTTPError:
        yield _line("error", message=f"无法连接 {label}，请检查网络、代理或证书。")
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, RecursionError):
        yield _line("error", message=f"{label} 返回的数据格式有误。")
