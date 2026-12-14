"""Model/provider routing shared by settings, previews and review execution."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from . import api, openai_api
from .model_catalog import discovered
from .models import Usage

OPENAI_MODELS = openai_api.OPENAI_MODELS
REVIEW_MODELS = api.MODELS + OPENAI_MODELS


def provider_for_model(model: str) -> str:
    """Resolve a supported model to its independent credential namespace."""
    if model in api.MODELS or discovered("deepseek", model):
        return "deepseek"
    if model in OPENAI_MODELS or discovered("openai", model):
        return "openai"
    raise ValueError("请选择支持的审查模型。")


def provider_label(model: str) -> str:
    """Return the concise provider label shown next to review results."""
    return "GPT" if provider_for_model(model) == "openai" else "DeepSeek"


def review_output_tokens(model: str) -> int:
    """Use the same output-token cap in preview and submission."""
    return openai_api.output_tokens(model) if provider_for_model(model) == "openai" else 2500


def review_estimate_cost(model: str, prompt: int, completion: int, hit: int = 0,
                         at: datetime | None = None, peak: bool = False) -> Decimal | None:
    """Return the common CNY budget estimate using each provider's pricing."""
    provider = provider_for_model(model)
    if model not in REVIEW_MODELS:
        return None
    if provider == "deepseek":
        return api.estimate_cost(model, prompt, completion, hit, at, peak)
    usd = openai_api.estimate_cost_usd(model, prompt, completion, hit, peak=peak)
    return (usd * openai_api.BUDGET_USD_TO_CNY).quantize(Decimal("0.00000001"))


def pricing_info(model: str) -> dict:
    """Describe the price table and optional fixed currency-budget conversion."""
    provider = provider_for_model(model)
    source = openai_api if provider == "openai" else api
    note = openai_api.PRICING_NOTE if provider == "openai" else "DeepSeek 人民币单价。"
    return {"provider": provider, "provider_label": provider_label(model),
            "price_source": source.PRICE_SOURCE, "price_checked_at": source.PRICE_DATE,
            "pricing_note": note if model in REVIEW_MODELS else "暂无已核验单价，费用未知。",
            "budget_usd_to_cny": str(openai_api.BUDGET_USD_TO_CNY) if provider == "openai" else None}


def enforce_cost_limit(estimate: Decimal | None, max_cost_cny: str) -> None:
    """Check a request estimate against the single-call budget before sending."""
    try:
        cap = Decimal(max_cost_cny)
        if not cap.is_finite() or not 0 < cap <= 100:
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("单次费用上限必须是大于零且不超过 100 元的数字。") from None
    if estimate is None:
        raise ValueError("此模型费用未知，无法核验单次费用上限。")
    if estimate > cap:
        raise ValueError(f"本次保守费用估算 ¥{estimate} 超过上限 ¥{cap}；请减小上下文或调整上限。")


def usage_for_model(model: str, **kwargs: Any) -> Usage:
    """Create a receipt placeholder with the selected provider's price metadata."""
    if provider_for_model(model) == "openai":
        return openai_api.unknown_usage(model, **kwargs)
    if model not in api.MODELS:
        kwargs.setdefault("estimated_cost_cny", "未知")
    return Usage(model=model, provider="deepseek", **kwargs)


def review_model_options() -> list[dict]:
    """Expose stable model IDs with labels for the compact model selector."""
    names = {"gpt-6.3-astra": "GPT-6.3 Astra", "gpt-6.1-terra": "GPT-6.1 Terra",
             "gpt-6-luna": "GPT-6 Luna",
             "gpt-6.2-sol": "GPT-6.2 Sol", "gpt-6.2-astra": "GPT-6.2 Astra",
             "gpt-6.1-sol": "GPT-6.1 Sol", "gpt-6-astra": "GPT-6 Astra",
             "gpt-5.4-mini": "GPT-5.4 mini · 轻量", "gpt-5.4": "GPT-5.4"}
    return [{"id": model, "name": names.get(model, model), "provider": provider_for_model(model)}
            for model in REVIEW_MODELS]
