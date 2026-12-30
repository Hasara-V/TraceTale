"""AI model access. Everything else in the engine uses get_llm(), never an SDK directly."""

from __future__ import annotations

from engine.config import cache_dir, load_settings
from engine.llm.base import LLM, FakeLLM, LLMError
from engine.llm.cache import CachedLLM, KeyedCache
from engine.llm.gemini import GeminiLLM

__all__ = ["LLM", "LLMError", "FakeLLM", "CachedLLM", "KeyedCache", "GeminiLLM", "get_llm"]


def get_llm(*, use_cache: bool = True) -> LLM:
    """Build the configured model. Settings are re-read each time so a new key works without restart."""
    settings = load_settings()
    model: LLM = GeminiLLM(settings.gemini_api_key, settings.gemini_model)
    return CachedLLM(model, cache_dir()) if use_cache else model
