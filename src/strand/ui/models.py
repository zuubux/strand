"""Model-id parsing and ranking helpers (no Qt imports)."""

from __future__ import annotations

import re
from typing import Any

NON_CHAT_MODEL_RE = re.compile(r"embed|bge|whisper|tts|dall-e|moderation", re.IGNORECASE)


def parse_model_names(payload: Any, ollama: bool = False) -> list[str]:
    """Chat-capable model ids from an OpenAI `/models` or Ollama `/api/tags` body."""
    if ollama:
        items, keys = payload.get("models", []), ("name", "model")
    else:
        items, keys = payload.get("data", []), ("id", "name")
    names: list[str] = []
    for item in items:
        name = next((str(item[k]).strip() for k in keys if item.get(k)), "")
        if name and not NON_CHAT_MODEL_RE.search(name) and name not in names:
            names.append(name)
    return names


# Lightweight upstream models are recognised by pattern, never by a pinned version string.
LIGHTWEIGHT_KEYWORDS = ("lite", "flash", "mini", "haiku", "nano", "small")
_HEAVY_MODEL_WORDS = frozenset({"o1", "o3", "r1", "opus", "reasoning"})
_LOCAL_LIGHT_WORDS = frozenset({"3b", "7b", "14b", "small", "mini"})


def _model_words(model_id: str) -> set[str]:
    return set(re.split(r"[^a-z0-9]+", model_id.lower()))


def _model_sort_key(model_id: str, default_model: str) -> tuple:
    """Sort key: pinned default, then `lite`, then other lightweight, standard, heavy/reasoning.

    Keywords are matched as whole tokens (so `gemini` is not `mini`); within a tier ids sort
    reverse-alphabetically, so newer versions come first.
    """
    words = _model_words(model_id)
    if model_id == default_model:
        tier = 0
    elif words & _HEAVY_MODEL_WORDS:
        tier = 4
    elif "lite" in words:
        tier = 1
    elif words & set(LIGHTWEIGHT_KEYWORDS):
        tier = 2
    else:
        tier = 3
    return (tier, tuple(-ord(c) for c in model_id) + (0,))


def pick_lightweight_model(models: list[str]) -> str:
    """First lightweight model in `models`, preferring `lite`, then `flash`; empty if none match."""
    for preferred in ("lite", "flash"):
        for model in models:
            if preferred in _model_words(model):
                return model
    for model in models:
        if _model_words(model) & set(LIGHTWEIGHT_KEYWORDS):
            return model
    return ""


def _extractor_sort_key(model_id: str) -> tuple:
    """Small local models (3b/7b/14b/small/mini) first, then alphabetical."""
    return (0 if _model_words(model_id) & _LOCAL_LIGHT_WORDS else 1, model_id)


__all__ = [
    "LIGHTWEIGHT_KEYWORDS",
    "NON_CHAT_MODEL_RE",
    "_HEAVY_MODEL_WORDS",
    "_LOCAL_LIGHT_WORDS",
    "_extractor_sort_key",
    "_model_sort_key",
    "_model_words",
    "parse_model_names",
    "pick_lightweight_model",
]
