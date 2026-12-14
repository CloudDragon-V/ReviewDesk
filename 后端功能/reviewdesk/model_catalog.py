"""Discover text models on the two fixed API hosts without submitting prompts."""

import re

PROVIDERS = {"openai": "OpenAI", "deepseek": "DeepSeek"}
_PATTERNS = {
    "openai": re.compile(r"gpt-(?:[5-9]|[1-9]\d{1,2})(?:\.\d+)?(?:-[a-z0-9]+)*", re.ASCII),
    "deepseek": re.compile(r"deepseek-[a-z0-9]+(?:[.-][a-z0-9]+)*", re.ASCII),
}
_NON_CHAT = frozenset({"image", "audio", "realtime", "transcribe", "tts", "embedding",
                       "embeddings", "search", "moderation", "video", "research", "codex",
                       "provisioned", "whisper", "instruct", "vision", "translate"})
_SNAPSHOT = re.compile(r"-[0-9]{4}-[0-9]{2}-[0-9]{2}$")
# Recognition is separate from the current account's picker. Keep previously
# recognised IDs valid for in-flight previews and receipts across a refresh.
_recognised: dict[str, set[str]] = {name: set() for name in PROVIDERS}


def is_candidate(provider: str, model: object) -> bool:
    pattern = _PATTERNS.get(provider)
    return bool(pattern and isinstance(model, str) and len(model) <= 96
                and pattern.fullmatch(model) and _NON_CHAT.isdisjoint(re.split(r"[.-]", model)))


def recognise(provider: str, ids: tuple[str, ...]) -> None:
    """Called on the UI thread only after cache validation or a current response."""
    _recognised[provider].update(model for model in ids if is_candidate(provider, model))


def discovered(provider: str, model: str) -> bool:
    return isinstance(model, str) and model in _recognised[provider]


def parse_models(provider: str, response: dict) -> tuple[str, ...]:
    """Ignore untrusted labels, non-text capabilities and duplicate dated aliases."""
    rows = response.get("data") if isinstance(response, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("模型目录格式异常。")
    ids = set()
    for item in rows:
        if not isinstance(item, dict) or not is_candidate(provider, item.get("id")):
            continue
        modes = [item.get(field) for field in ("input_modalities", "output_modalities")]
        if any(m is not None and (not isinstance(m, list) or "text" not in m) for m in modes):
            continue
        ids.add(item["id"])
    if not ids or len(ids) > 1024:
        raise ValueError("模型目录未返回可识别的文本模型。")
    return tuple(sorted((m for m in ids if _SNAPSHOT.sub("", m) == m
                         or _SNAPSHOT.sub("", m) not in ids), reverse=True))


def fetch_models(provider: str, key: str) -> tuple[str, ...]:
    """Use the existing bounded, redirect-blocked transports. No balance or generation calls."""
    from .api import DeepSeekClient
    from .openai_api import OpenAIClient

    if provider == "openai":
        response = OpenAIClient(key, timeout=7).check_connection()
    elif provider == "deepseek":
        response = DeepSeekClient(key, timeout=7).list_models()
    else:
        raise ValueError("未知服务。")
    return parse_models(provider, response)
