"""LLM selection.

LLM_PROVIDER=auto picks OpenAI (or any OpenAI-compatible API) when OPENAI_API_KEY is set, otherwise a local
Ollama server when it is reachable and has the model, otherwise none. With no LLM the Case Summary agent uses
its template writer and the Risk Analysis agent skips the optional LLM follow-up; everything else is the same.

Ollama is reached through its OpenAI-compatible endpoint, so one client class covers both.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import httpx
from langchain_core.language_models import BaseChatModel

from . import config

log = logging.getLogger("agentbank.llm")


@dataclass
class LLMInfo:
    provider: str  # openai | ollama | none
    model: str
    reason: str

    @property
    def label(self) -> str:
        return "template (no LLM)" if self.provider == "none" else f"{self.provider}:{self.model}"


_lock = threading.Lock()
_cached: tuple[BaseChatModel | None, LLMInfo] | None = None


def _ollama_ready() -> bool:
    try:
        r = httpx.get(f"{config.OLLAMA_BASE_URL}/api/tags", timeout=2)
        names = {m["name"] for m in r.json().get("models", [])}
        return config.OLLAMA_MODEL in names or f"{config.OLLAMA_MODEL}:latest" in names
    except Exception:
        return False


def _openai(base_url: str | None, key: str, model: str) -> BaseChatModel:
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(model=model, api_key=key, base_url=base_url, temperature=0, timeout=config.LLM_TIMEOUT, max_retries=1)


def get_llm(refresh: bool = False) -> tuple[BaseChatModel | None, LLMInfo]:
    global _cached
    with _lock:
        if _cached is not None and not refresh:
            return _cached
        choice = config.LLM_PROVIDER
        result: tuple[BaseChatModel | None, LLMInfo]
        if choice in ("auto", "openai") and config.OPENAI_API_KEY:
            result = (
                _openai(config.OPENAI_BASE_URL, config.OPENAI_API_KEY, config.OPENAI_MODEL),
                LLMInfo("openai", config.OPENAI_MODEL, "OPENAI_API_KEY set"),
            )
        elif choice in ("auto", "ollama") and _ollama_ready():
            result = (
                _openai(f"{config.OLLAMA_BASE_URL}/v1", "ollama", config.OLLAMA_MODEL),
                LLMInfo("ollama", config.OLLAMA_MODEL, "local Ollama reachable"),
            )
        else:
            reason = "LLM_PROVIDER=none" if choice == "none" else "no OPENAI_API_KEY and no reachable Ollama model"
            if choice in ("openai", "ollama"):
                log.warning("LLM_PROVIDER=%s is not available; using the template writer", choice)
            result = (None, LLMInfo("none", "", reason))
        _cached = result
        return result
