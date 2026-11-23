"""Optional one-call expansion of the user's question for local code search."""

from decimal import Decimal, InvalidOperation
import re

from .api import ApiError, DeepSeekClient, estimate_cost
from .context import estimate_tokens, redact_secrets
from .models import Usage


PROMPT = """根据用户关于 Python 项目的问题，给本地代码搜索提供少量英文查询词。
按问题中的不同动作或数据分别给 1 至 3 组。每组用 2 至 6 个简短的英文代码词，
用空格分开，通常包括实体名和动词。保留用户提供的标识符。不要猜测具体路径，
不要回答问题或索要源码。只返回 JSON，例如 {"groups":["parse configuration","file read"]}。"""
MAX_OUTPUT = 160


def preview_query(query: str, model: str, max_cost_cny: str) -> dict:
    """Prepare the exact question and peak-rate upper estimate before any request."""
    question = redact_secrets(query.strip())
    if not question or len(question) > 2000:
        raise ValueError("请输入 1 至 2000 字的问题。")
    tokens = estimate_tokens(PROMPT + question) + 128
    upper = estimate_cost(model, tokens, MAX_OUTPUT, peak=True)
    try:
        cap = Decimal(max_cost_cny)
        if not cap.is_finite() or cap <= 0:
            raise ValueError()
    except (InvalidOperation, ValueError):
        raise ValueError("请填写有效的单次费用上限。") from None
    if upper > cap:
        raise ValueError(f"改写搜索词的保守估算 ¥{upper} 超过单次上限 ¥{cap}。")
    return {"context": question, "model": model, "estimated_tokens": tokens,
            "estimated_cost_cny": str(upper), "max_output_tokens": MAX_OUTPUT}


def rewrite_query(prepared: dict, key: str) -> tuple[list[str], Usage]:
    """Use only the previewed question; generated terms are never source evidence."""
    data, usage = DeepSeekClient(key).complete(PROMPT, prepared["context"], prepared["model"],
                                             MAX_OUTPUT, list_field="groups")
    groups = []
    for entry in data["groups"][:3]:
        if isinstance(entry, str):
            terms = re.findall(r"[A-Za-z_][A-Za-z0-9_]{0,63}", entry)[:6]
            group = " ".join(dict.fromkeys(terms))
            if group and group not in groups:
                groups.append(group)
    if not groups:
        raise ApiError("format", "模型没有给出可用的英文搜索词，可继续使用原问题。", usage)
    return groups, usage
