"""One user-approved choice, predicate or score on OpenAI's Decisions endpoint."""

import math
import re
from dataclasses import asdict
from decimal import Decimal

from . import openai_api
from .api import ApiError
from .context import redact_secrets

MODEL = "gpt-6-luna"
_GUIDE = "https://developers.openai.com/api/docs/guides/decisions#pricing-and-availability"
_INVALID = "决策结果不完整或与本次问题不匹配，请核对平台用量。"


class DecisionError(ValueError):
    """Report a fixed message while preserving returned usage for unsuccessful answers."""

    def __init__(self, message: str, usage: dict):
        super().__init__(message)
        self.usage = usage


def _usage(raw: object) -> dict:
    """Use standard short-context input rates. The Decisions API does not bill output tokens."""
    receipt = openai_api.parse_usage(raw, MODEL)
    result = asdict(receipt)
    result.update(price_source=_GUIDE, price_checked_at="2026-12-13",
                  estimated_cost_usd=None, estimated_cost_cny="未知",
                  note="决策接口用量或计费明细不足，金额未知。")
    details = raw.get("input_tokens_details") if isinstance(raw, dict) else None
    if (receipt.actual and receipt.prompt_tokens <= 65_536 and isinstance(details, dict)
            and {"cached_tokens", "cache_write_tokens"} <= details.keys()):
        usd = openai_api.estimate_cost_usd(MODEL, receipt.prompt_tokens, 0, receipt.cache_hit_tokens,
                                            cache_write=receipt.cache_write_tokens)
        result.update(estimated_cost_usd=str(usd.quantize(Decimal("0.000000001"))),
                      estimated_cost_cny=str((usd * openai_api.BUDGET_USD_TO_CNY).quantize(Decimal("0.000000001"))),
                      note="按决策接口标准短上下文输入及缓存费率估算，输出免费，未计区域附加费。")
    return result


def _text(value: str, label: str, maximum: int, key: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{label}不能为空且不能超过 {maximum} 个字符。")
    if (any(not c.isprintable() and c not in "\n\r\t" for c in value)
            or (key and key in value) or redact_secrets(value) != value):
        raise ValueError(f"请先移除{label}中的敏感内容或特殊控制字符。")
    return value.strip()


def _options(values: list[str], upper: int, key: str) -> list[str]:
    if not isinstance(values, list) or not 2 <= len(values) <= upper:
        raise ValueError(f"请提供 2 至 {upper} 个不同的选项。")
    options = [_text(v, "选项", 1000, key) for v in values]
    if len(set(options)) != len(options) or any(not v.isprintable() for v in options):
        raise ValueError("选项应为互不重复的单行文本。")
    return options


def _number(value: object, upper: int = 1) -> float:
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not 0 <= value <= upper or not math.isfinite(value)):
        raise ValueError(_INVALID)
    return float(value)


def _answer(data: dict, kind: str, options: list[str]) -> dict:
    model, answers = data.get("model"), data.get("answers")
    if (not isinstance(model, str) or not re.fullmatch(r"gpt-6-luna(?:-\d{4}-\d{2}-\d{2})?", model, re.ASCII)
            or not isinstance(answers, list) or len(answers) != 1 or not isinstance(answers[0], dict)):
        raise ValueError(_INVALID)
    answer = answers[0]
    if answer.get("type") == "refusal":
        raise ValueError("模型拒绝回答本次决策问题，请调整任务或判断标准。")
    if answer.get("type") != kind:
        raise ValueError(_INVALID)
    if kind == "predicate":
        return {"probability": _number(answer.get("probability"))}
    rows = answer.get("probabilities")
    if not isinstance(rows, list) or len(rows) != len(options) or not all(isinstance(row, dict) for row in rows):
        raise ValueError(_INVALID)
    found = {}
    for row in rows:
        label = row.get("label" if kind == "score" else "value")
        if not isinstance(label, str) or label not in options or label in found:
            raise ValueError(_INVALID)
        found[label] = _number(row.get("probability"))
        if kind == "score" and (type(row.get("value")) is not int or row["value"] != options.index(label)):
            raise ValueError(_INVALID)
    if not math.isclose(sum(found.values()), 1., abs_tol=.001):
        raise ValueError(_INVALID)
    confidence = _number(answer.get("confidence"))
    if kind == "choice":
        choice = answer.get("choice")
        if choice not in options:
            raise ValueError(_INVALID)
        return {"choice": choice, "confidence": confidence,
                "probabilities": [{"value": v, "probability": found[v]} for v in options]}
    score_value = _number(answer.get("score"), len(options) - 1)
    if not math.isclose(score_value, sum(i * found[v] for i, v in enumerate(options)), abs_tol=.01):
        raise ValueError(_INVALID)
    return {"score": score_value, "confidence": confidence,
            "probabilities": [{"label": v, "value": i, "probability": found[v]} for i, v in enumerate(options)]}


def _ask(key: str, task: str, criteria: str, kind: str, labels: list[str] | None = None) -> dict:
    try:
        # Reuse the official-host, no-redirect, bounded (2 MB) transport without automatic retries.
        client = openai_api.OpenAIClient(key, timeout=45)
        key = key.strip()
        task = _text(task, "任务", 12000, key)
        criteria = _text(criteria, "判断标准", 4000, key)
        question: dict = {"type": kind, "instructions": criteria}
        options = []
        if kind != "predicate":
            options = _options(labels or [], 10 if kind == "score" else 255, key)
            if kind == "choice":
                question["choices"] = [{"value": v} for v in options]
            else:
                question["levels"] = [{"label": v} for v in options]
        if len("".join((task, criteria, *options)).encode("utf-8")) > 65_536:
            raise ValueError("本次决策文本合计超过 64 KiB，请精简任务或选项。")
        payload = {"model": MODEL, "input": task, "questions": [question]}
        data = client._request("/decisions", payload)
    except ApiError as exc:
        raise ValueError(str(exc)) from None
    receipt = _usage(data.get("usage"))
    try:
        fields = _answer(data, kind, options)
    except ValueError as exc:
        raise DecisionError(str(exc), receipt) from None
    return {"model": MODEL, "type": kind, **fields, "usage": receipt}


def decide(key: str, task: str, choices: list[str], criteria: str = "") -> dict:
    """Select one of 2–255 distinct options and report its confidence and distribution."""
    return _ask(key, task, criteria or "请根据给定任务选择最合适的方案。", "choice", choices)


def probability(key: str, task: str, criteria: str) -> dict:
    """Return the estimated probability that the input satisfies a statement."""
    return _ask(key, task, criteria, "predicate")


def score(key: str, task: str, levels: list[str], criteria: str = "") -> dict:
    """Score against 2–10 ordered labels, starting at zero and retaining per-level probabilities."""
    return _ask(key, task, criteria or "请按照给定的从低到高的等级对输入评分。", "score", levels)
