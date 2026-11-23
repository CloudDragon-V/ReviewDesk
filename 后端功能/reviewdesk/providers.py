"""Model/provider routing shared by settings, previews and review execution."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from . import api, openai_api
from .models import Usage

OPENAI_MODELS = openai_api.OPENAI_MODELS
REVIEW_MODELS = api.MODELS + OPENAI_MODELS


def provider_for_model(model: str) -> str:
    """Resolve a supported model to its independent credential namespace."""
    if model in api.MODELS:
        return "deepseek"
    if model in OPENAI_MODELS:
        return "openai"
    raise ValueError("请选择支持的审查模型。")


def provider_label(model: str) -> str:
    """Return the concise provider label shown next to review results."""
    return "GPT" if provider_for_model(model) == "openai" else "DeepSeek"


def review_output_tokens(model: str) -> int:
    """Use the same output-token cap in preview and submission."""
    return openai_api.output_tokens(model) if provider_for_model(model) == "openai" else 2500


def review_estimate_cost(model: str, prompt: int, completion: int, hit: int = 0,
                         at: datetime | None = None, peak: bool = False) -> Decimal:
    """Return the common CNY budget estimate using each provider's pricing."""
    if provider_for_model(model) == "deepseek":
        return api.estimate_cost(model, prompt, completion, hit, at, peak)
    usd = openai_api.estimate_cost_usd(model, prompt, completion, hit, peak=peak)
    return (usd * openai_api.BUDGET_USD_TO_CNY).quantize(Decimal("0.00000001"))


def pricing_info(model: str) -> dict:
    """Describe the price table and optional fixed currency-budget conversion."""
    provider = provider_for_model(model)
    source = openai_api if provider == "openai" else api
    return {"provider": provider, "provider_label": provider_label(model),
            "price_source": source.PRICE_SOURCE, "price_checked_at": source.PRICE_DATE,
            "pricing_note": openai_api.PRICING_NOTE if provider == "openai" else "DeepSeek 人民币单价。",
            "budget_usd_to_cny": str(openai_api.BUDGET_USD_TO_CNY) if provider == "openai" else None}


def enforce_cost_limit(estimate: Decimal, max_cost_cny: str) -> None:
    """Check a request estimate against the single-call budget before sending."""
    try:
        cap = Decimal(max_cost_cny)
        if not cap.is_finite() or not 0 < cap <= 100:
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("单次费用上限必须是大于零且不超过 100 元的数字。") from None
    if estimate > cap:
        raise ValueError(f"本次保守费用估算 ¥{estimate} 超过上限 ¥{cap}；请减小上下文或调整上限。")


def usage_for_model(model: str, **kwargs: Any) -> Usage:
    """Create a receipt placeholder with the selected provider's price metadata."""
    if provider_for_model(model) == "openai":
        return openai_api.unknown_usage(model, **kwargs)
    return Usage(model=model, provider="deepseek", **kwargs)


def review_model_options() -> list[dict]:
    """Expose stable model IDs with labels for the compact model selector."""
    names = {"gpt-6.2-sol": "GPT-6.2 Sol · 推荐", "gpt-6.2-astra": "GPT-6.2 Astra · 旗舰",
             "gpt-6.1-sol": "GPT-6.1 Sol", "gpt-6-astra": "GPT-6 Astra",
             "gpt-5.4-mini": "GPT-5.4 mini · 轻量", "gpt-5.4": "GPT-5.4"}
    return [{"id": model, "name": names.get(model, model), "provider": provider_for_model(model)}
            for model in REVIEW_MODELS]
