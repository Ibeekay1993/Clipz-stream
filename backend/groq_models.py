"""Shared Groq chat-model resolution & JSON parsing helpers for Clipz AI features."""
import json
import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger("backend_core")

_CACHE_LOCK = threading.Lock()
_GROQ_CHAT_MODELS_CACHE: List[str] = []


def _model_rank(model_id: str) -> int:
    low = (model_id or "").lower()
    if "llama-3.1-8b" in low or "llama-4" in low or "llama-3.3" in low:
        return 0
    if "qwen" in low:
        return 1
    if "openai/gpt-oss" in low:
        # Strict JSON mode can fail on tiny max_tokens with reasoning-heavy gpt-oss models.
        return 3
    if "allam" in low:
        return 4
    return 2


def resolve_groq_chat_models(client: Any, env_var: str = "CLIPZ_SELECTOR_MODEL") -> List[str]:
    """Return fast, reliable Groq chat models discovered from client.models.list()."""
    global _GROQ_CHAT_MODELS_CACHE
    env_model = (os.getenv(env_var) or "").strip()
    preferred = [
        m
        for m in [
            env_model,
            "llama-3.1-8b-instant",
            "meta-llama/llama-4-scout-17b-16e-instruct",
            "meta-llama/llama-4-maverick-17b-128e-instruct",
            "llama-3.3-70b-versatile",
            "qwen/qwen3.8-27b",
            "qwen/qwen3-32b",
        ]
        if m
    ]
    with _CACHE_LOCK:
        cached = list(_GROQ_CHAT_MODELS_CACHE)
    if cached:
        matched = [m for m in preferred if m in cached]
        remaining = [m for m in cached if m not in matched]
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
            live_ids.sort(key=_model_rank)
            with _CACHE_LOCK:
                _GROQ_CHAT_MODELS_CACHE = list(live_ids)
            matched = [m for m in preferred if m in live_ids]
            remaining = [m for m in live_ids if m not in matched]
            return matched + remaining
    except Exception as exc:
        logger.warning(f"Could not list Groq models: {exc}")
    return list(dict.fromkeys(preferred))


def strip_reasoning_blocks(text: str) -> str:
    """Remove optional <think>...</think> blocks emitted by reasoning models."""
    return re.sub(r"<think>[\s\S]*?</think>", "", str(text or ""), flags=re.IGNORECASE).strip()


def parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Extract and parse a JSON object cleanly after stripping optional reasoning/code-fence wrappers."""
    cleaned = strip_reasoning_blocks(text)
    if "```json" in cleaned:
        cleaned = cleaned.split("```json", 1)[1].split("```", 1)[0].strip()
    elif cleaned.startswith("```") and "```" in cleaned[3:]:
        cleaned = cleaned.split("```", 2)[1].strip()
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None
