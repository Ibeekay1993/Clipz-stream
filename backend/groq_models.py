"""Shared Groq chat-model resolution helpers for clip selection, captioning, and Draft Studio."""
import logging
import os
from typing import Any, List

logger = logging.getLogger("backend_core")

_GROQ_CHAT_MODELS_CACHE: List[str] = []


def resolve_groq_chat_models(client: Any, env_var: str = "CLIPZ_SELECTOR_MODEL") -> List[str]:
    """Return fast, currently active Groq chat models using live client.models.list() discovery."""
    global _GROQ_CHAT_MODELS_CACHE
    env_model = (os.getenv(env_var) or "").strip()
    preferred = [
        m
        for m in [
            env_model,
            "llama-3.1-8b-instant",
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "meta-llama/llama-4-scout-17b-16e-instruct",
            "qwen/qwen3-32b",
            "llama-3.3-70b-versatile",
        ]
        if m
    ]
    if _GROQ_CHAT_MODELS_CACHE:
        matched = [m for m in preferred if m in _GROQ_CHAT_MODELS_CACHE]
        remaining = [m for m in _GROQ_CHAT_MODELS_CACHE if m not in matched]
        return matched + remaining
    try:
        listed = client.models.list()
        live_ids = [
            m.id
            for m in (getattr(listed, "data", None) or [])
            if getattr(m, "id", None)
            and not any(skip in m.id.lower() for skip in ("whisper", "tts", "guard", "embed", "playai", "orpheus"))
        ]
        if live_ids:
            # Put general instruction-tuned Llama/GPT/Qwen models ahead of niche/legacy ones (like allam).
            live_ids.sort(key=lambda mid: (1 if "allam" in mid.lower() else 0))
            _GROQ_CHAT_MODELS_CACHE = live_ids
            matched = [m for m in preferred if m in live_ids]
            remaining = [m for m in live_ids if m not in matched]
            return matched + remaining
    except Exception as exc:
        logger.warning(f"Could not list Groq models: {exc}")
    return list(dict.fromkeys(preferred))


def strip_reasoning_blocks(text: str) -> str:
    """Remove optional <think>...</think> reasoning blocks emitted by reasoning models before parsing/returning."""
    import re
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", str(text or ""), flags=re.IGNORECASE).strip()
    return cleaned

