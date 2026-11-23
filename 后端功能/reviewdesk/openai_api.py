"""OpenAI Responses transport and dated standard-tier token pricing."""

import http.client
import json
import socket
import urllib.error
import urllib.request
from decimal import Decimal
from typing import Any

from .api import ApiError, JsonApiClient
from .models import Usage

BASE_URL = "https://api.openai.com/v1"
PRICE_SOURCE = "https://developers.openai.com/api/docs/pricing"
PRICE_DATE = "2026-11-22"
BUDGET_USD_TO_CNY = Decimal("7.20")
PRICING_NOTE = "美元单价按 1 USD = 7.20 CNY 的固定预算系数折算；该系数用于预算，不是实时汇率。"
# USD / million: input, cached input, cache write, output. Official model pages:
# https://developers.openai.com/api/docs/models/{model}
PRICES = {
    "gpt-6.2-sol": ("2", "0.10", "2.50", "10"),
    "gpt-6.2-astra": ("8", "0.40", "10", "40"),
    "gpt-6.1-sol": ("2", "0.10", "2.50", "10"),
    "gpt-6-astra": ("10", "1", "12.50", "50"),
    "gpt-5.4-mini": ("0.75", "0.075", "0.75", "4.50"),
    "gpt-5.4": ("2.50", "0.25", "2.50", "15"),
}
OPENAI_MODELS = tuple(PRICES)
REASONING_MODELS = frozenset(("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6-astra"))


def output_tokens(model: str) -> int:
    """Include room for reasoning tokens in the reviewed request budget."""
    return 8192 if model in REASONING_MODELS else 2500


def estimate_cost_usd(model: str, prompt: int, completion: int, hit: int = 0,
                      *, cache_write: int = 0, peak: bool = False) -> Decimal:
    """Estimate a standard-tier bill; previews allow for uncached cache writes."""
    if model not in PRICES:
        raise ValueError("请选择支持的 GPT 模型。")
    input_rate, hit_rate, write_rate, output_rate = map(Decimal, PRICES[model])
    hit = min(max(0, hit), max(0, prompt))
    writes = prompt - hit if peak else min(max(0, cache_write), max(0, prompt - hit))
    return ((prompt-hit-writes)*input_rate + hit*hit_rate + writes*write_rate + completion*output_rate) / Decimal(1_000_000)


def unknown_usage(model: str, **kwargs: Any) -> Usage:
    """Attach OpenAI prices even when a failed request has no usage receipt."""
    values = {"provider": "openai", "model": model, "price_source": PRICE_SOURCE,
              "price_checked_at": PRICE_DATE, "budget_usd_to_cny": str(BUDGET_USD_TO_CNY),
              "pricing_note": PRICING_NOTE}
    values.update(kwargs)
    return Usage(**values)


def parse_usage(data: Any, model: str) -> Usage:
    """Map Responses input/output totals, cached input and cache-write tokens."""
    unknown = unknown_usage(model, note="OpenAI 未返回完整用量。")
    if not isinstance(data, dict):
        return unknown
    prompt, completion = data.get("input_tokens"), data.get("output_tokens")
    details = data.get("input_tokens_details", {})
    if details is None:
        details = {}
    if not isinstance(details, dict):
        return unknown
    hit, writes = details.get("cached_tokens", 0), details.get("cache_write_tokens", 0)
    if any(type(n) is not int or not 0 <= n <= 2_000_000 for n in (prompt, completion, hit, writes)):
        return unknown
    if hit + writes > prompt or ("total_tokens" in data and (
            type(data["total_tokens"]) is not int or data["total_tokens"] != prompt + completion)):
        return unknown
    usd = estimate_cost_usd(model, prompt, completion, hit, cache_write=writes)
    return unknown_usage(model, prompt_tokens=prompt, completion_tokens=completion,
                         cache_hit_tokens=hit, cache_write_tokens=writes, actual=True,
                         estimated_cost_usd=str(usd.quantize(Decimal("0.00000001"))),
                         estimated_cost_cny=str((usd*BUDGET_USD_TO_CNY).quantize(Decimal("0.00000001"))),
                         note="API 返回 token 用量；按标准档单价估算美元费用并折算预算。")


class OpenAIClient(JsonApiClient):
    """Official-host requests with a timeout and no automatic paid retries."""

    def __init__(self, api_key: str, timeout: float = 120):
        if (not isinstance(api_key, str) or not api_key.strip() or len(api_key) > 512
                or any(not 33 <= ord(char) <= 126 for char in api_key.strip())):
            raise ApiError("authentication", "请在设置中填写有效的 OpenAI API Key。")
        self._key = api_key.strip()
        self.timeout = timeout

    def _request(self, path: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(BASE_URL + path, data=body, headers={
            "Authorization": "Bearer " + self._key,
            "Content-Type": "application/json", "User-Agent": "ReviewDesk"})
        try:
            return self._read_json_response(request, "OpenAI 响应超过大小限制。")
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code in (401, 403):
                raise ApiError("authentication", "OpenAI 鉴权失败，请检查密钥和权限。") from None
            if code == 429:
                raise ApiError("rate_limit", "OpenAI 请求受限，请检查账户额度或稍后重试。") from None
            if code >= 500:
                raise ApiError("server", "OpenAI 服务暂时异常，请稍后重试。") from None
            raise ApiError("request", f"OpenAI 拒绝请求（HTTP {code}），请检查模型权限与配置。") from None
        except (TimeoutError, socket.timeout):
            raise ApiError("timeout", "OpenAI 请求超时，请检查连接与平台用量。") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise ApiError("timeout", "OpenAI 请求超时，请检查连接与平台用量。") from None
            raise ApiError("network", "无法连接 OpenAI，请检查网络、代理或证书。") from None
        except (http.client.HTTPException, OSError):
            raise ApiError("network", "OpenAI 连接中断，请检查网络与平台用量。") from None
        except (UnicodeError, ValueError, RecursionError):
            raise ApiError("format", "OpenAI 返回的内容不是有效 JSON 对象。") from None

    def check_connection(self) -> dict:
        """Validate credentials by listing model access without generating text."""
        response = self._request("/models")
        if not isinstance(response.get("data"), list):
            raise ApiError("format", "OpenAI 返回的模型列表格式无效。")
        return response

    def complete(self, system_prompt: str, context: str, model: str = "gpt-6.2-sol",
                 max_tokens: int | None = None, *, reasoning: bool = False,
                 list_field: str = "findings") -> tuple[dict, Usage]:
        """Request a JSON report and retain usage when the reply is incomplete."""
        text, usage = self._answer(system_prompt, context, model, max_tokens or output_tokens(model),
                                   reasoning=reasoning, json_output=True)
        return self._parse_report(text, usage, list_field)

    def chat(self, instructions: str, messages: list[dict], model: str, max_tokens: int) -> tuple[str, Usage]:
        """Return final response text using the stateless Responses endpoint."""
        return self._answer(instructions, messages, model, max_tokens)

    def _answer(self, instructions: str, context: str | list[dict], model: str, max_tokens: int, *,
                reasoning: bool = False, json_output: bool = False) -> tuple[str, Usage]:
        if model not in OPENAI_MODELS:
            raise ApiError("model", "请选择支持的 GPT 模型。")
        effort = "high" if reasoning else "medium" if model in REASONING_MODELS else "none"
        payload = {"model": model, "instructions": instructions, "input": context,
                   "reasoning": {"effort": effort}, "max_output_tokens": max_tokens,
                   "store": False, "stream": False, "service_tier": "default"}
        if json_output:
            payload["text"] = {"format": {"type": "json_object"}}
        data = self._request("/responses", payload)
        usage = parse_usage(data.get("usage"), model)
        if data.get("status") != "completed":
            raise ApiError("incomplete", "GPT 回复未完成，请调整范围后重试。", usage)
        try:
            output = data["output"]
            if not isinstance(output, list):
                raise ValueError("output")
            parts = []
            for item in output:
                if not isinstance(item, dict):
                    raise ValueError("output item")
                if item.get("type") != "message":
                    continue
                if item.get("status", "completed") != "completed" or not isinstance(item.get("content"), list):
                    raise ValueError("message")
                for content in item["content"]:
                    if not isinstance(content, dict):
                        raise ValueError("content")
                    if content.get("type") == "refusal":
                        raise ApiError("refusal", "OpenAI 未接受这次请求，请调整内容。", usage)
                    if content.get("type") == "output_text":
                        if not isinstance(content.get("text"), str):
                            raise ValueError("text")
                        parts.append(content["text"])
            text = "".join(parts)
            if not text.strip():
                raise ValueError("empty")
        except (KeyError, TypeError, ValueError):
            raise ApiError("format", "GPT 回复为空或格式无效；已保留返回用量。", usage) from None
        return self._redact_tree(text), usage
