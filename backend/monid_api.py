"""Monid Layer-1 YouTube Intelligence Service (Search, Metadata, Comments, Timed Transcripts).

Uses MONID_API_KEY strictly server-side (`https://api.monid.ai/v1`) with in-memory TTL
caching so the free-tier allowance (50 calls/hour, 200 calls/day across social tools)
is conserved across public Clipz users.

Important: Monid Free Social tools (`/free/youtube/*`, provider `sft`) return metadata
and transcripts only—they never provide binary MP4 video files.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger("clipz_monid")

MONID_API_BASE = (os.getenv("MONID_API_BASE") or "https://api.monid.ai").rstrip("/")
MONID_YT_PROVIDER = (os.getenv("MONID_YT_PROVIDER") or "sft").strip()

_CACHE_LOCK = threading.Lock()
_SCHEMA_CACHE: Dict[str, Dict[str, Any]] = {}
_RESULT_CACHE: Dict[str, Dict[str, Any]] = {}


def is_monid_configured() -> bool:
    key = (os.getenv("MONID_API_KEY") or "").strip()
    return bool(key and key.lower() != "dummy")


def _auth_headers() -> Dict[str, str]:
    key = (os.getenv("MONID_API_KEY") or "").strip()
    if not key or key.lower() == "dummy":
        raise RuntimeError("MONID_API_KEY is not configured.")
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _cache_get(key: str) -> Optional[Any]:
    now = time.time()
    with _CACHE_LOCK:
        entry = _RESULT_CACHE.get(key)
        if not entry:
            return None
        if entry["expires_at"] <= now:
            _RESULT_CACHE.pop(key, None)
            return None
        return entry["value"]


def _cache_set(key: str, value: Any, ttl_sec: int) -> Any:
    now = time.time()
    with _CACHE_LOCK:
        if len(_RESULT_CACHE) > 400:
            expired = [k for k, v in _RESULT_CACHE.items() if v["expires_at"] <= now]
            for k in expired:
                _RESULT_CACHE.pop(k, None)
            if len(_RESULT_CACHE) > 380:
                for k in list(_RESULT_CACHE.keys())[:100]:
                    _RESULT_CACHE.pop(k, None)
        _RESULT_CACHE[key] = {"value": value, "expires_at": now + ttl_sec}
    return value


def _inspect_input_schema(endpoint: str) -> Dict[str, Any]:
    """Fetch and cache the input schema of a Monid endpoint once per container."""
    cache_key = f"{MONID_YT_PROVIDER}:{endpoint}"
    with _CACHE_LOCK:
        if cache_key in _SCHEMA_CACHE:
            return _SCHEMA_CACHE[cache_key]
    try:
        resp = requests.post(
            f"{MONID_API_BASE}/v1/inspect",
            headers=_auth_headers(),
            json={"provider": MONID_YT_PROVIDER, "endpoint": endpoint},
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
            schema = (
                data.get("inputSchema")
                or data.get("input_schema")
                or data.get("parameters")
                or {}
            )
            if isinstance(schema, dict):
                with _CACHE_LOCK:
                    _SCHEMA_CACHE[cache_key] = schema
                return schema
    except Exception as exc:
        logger.debug("Monid inspect failed for %s: %s", endpoint, exc)
    return {}


def _build_payload(endpoint: str, primary_value: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Map semantic query/url/videoId arguments cleanly against Monid's inspected inputSchema."""
    schema = _inspect_input_schema(endpoint)
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []

    payload: Dict[str, Any] = {}
    is_search = endpoint.endswith("/search")

    if props:
        for k in props.keys():
            lk = k.lower()
            if is_search and lk in {"query", "q", "keyword", "search", "term"}:
                payload[k] = primary_value
                break
            if not is_search and lk in {"url", "videourl", "video_url", "link"}:
                val = primary_value
                if not val.startswith("http"):
                    val = f"https://www.youtube.com/watch?v={val}"
                payload[k] = val
                break
            if not is_search and lk in {"videoid", "video_id", "id"}:
                val = primary_value
                m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([0-9A-Za-z_-]{11})", val)
                payload[k] = m.group(1) if m else val
                break

        if not payload and required:
            payload[required[0]] = primary_value
        if extra:
            for k, v in extra.items():
                if k in props:
                    payload[k] = v
    else:
        if is_search:
            payload = {"query": primary_value}
        elif primary_value.startswith("http"):
            payload = {"url": primary_value}
        else:
            payload = {"url": f"https://www.youtube.com/watch?v={primary_value}", "videoId": primary_value}
        if extra:
            payload.update(extra)

    return payload


def run_monid_endpoint(endpoint: str, input_data: Dict[str, Any], timeout: int = 20) -> Any:
    """Execute a Monid endpoint via /v1/run (handles both sync 200 and async 202 polling)."""
    headers = _auth_headers()
    resp = requests.post(
        f"{MONID_API_BASE}/v1/run",
        headers=headers,
        json={"provider": MONID_YT_PROVIDER, "endpoint": endpoint, "input": input_data},
        timeout=timeout,
    )
    if resp.status_code == 429:
        raise RuntimeError("Monid daily/hourly free lookup limit reached.")
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()

    if resp.status_code == 202 and isinstance(data, dict) and data.get("runId"):
        run_id = data["runId"]
        deadline = time.time() + min(25, timeout)
        while time.time() < deadline:
            time.sleep(1.0)
            poll = requests.get(f"{MONID_API_BASE}/v1/runs/{run_id}", headers=headers, timeout=10)
            poll.raise_for_status()
            pdata = poll.json()
            status = str(pdata.get("status") or "").upper()
            if status == "COMPLETED":
                return pdata.get("output") or pdata.get("result") or pdata.get("data") or pdata
            if status in {"FAILED", "BLOCKED", "STOPPED", "TIMED_OUT"}:
                raise RuntimeError(f"Monid run failed with status {status}")
        raise RuntimeError("Monid lookup timed out.")

    if isinstance(data, dict):
        for field in ("output", "result", "data"):
            if field in data and data[field] is not None:
                return data[field]
    return data


def search_youtube(query: str, limit: int = 8) -> List[Dict[str, Any]]:
    """Search YouTube videos via Monid `/free/youtube/search` with 15-minute cache."""
    clean_q = re.sub(r"\s+", " ", (query or "").strip())
    if not clean_q:
        return []
    limit = max(1, min(int(limit or 8), 15))
    cache_key = f"search:{clean_q.lower()}:{limit}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    payload = _build_payload("/free/youtube/search", clean_q, {"limit": limit, "maxResults": limit})
    raw = run_monid_endpoint("/free/youtube/search", payload)
    items_raw = []
    if isinstance(raw, list):
        items_raw = raw
    elif isinstance(raw, dict):
        items_raw = raw.get("videos") or raw.get("items") or raw.get("results") or []

    results: List[Dict[str, Any]] = []
    for entry in items_raw[:limit]:
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("videoId") or entry.get("id") or "").strip()
        url = str(entry.get("url") or "").strip()
        if not url and vid:
            url = f"https://www.youtube.com/watch?v={vid}"
        if not vid and url:
            m = re.search(r"(?:v=|youtu\.be/|shorts/)([0-9A-Za-z_-]{11})", url)
            vid = m.group(1) if m else ""
        if not url:
            continue
        results.append({
            "id": vid,
            "url": url,
            "title": str(entry.get("title") or "YouTube Video"),
            "channel": str(entry.get("channelName") or entry.get("channel") or entry.get("author") or ""),
            "duration": str(entry.get("durationText") or entry.get("duration") or ""),
            "views": str(entry.get("views") or entry.get("viewCount") or ""),
            "thumbnail": str(entry.get("thumbnail") or (f"https://img.youtube.com/vi/{vid}/hqdefault.jpg" if vid else "")),
            "published": str(entry.get("publishedTime") or entry.get("publishedAt") or ""),
            "source": "monid",
        })
    return _cache_set(cache_key, results, ttl_sec=900)


def get_video_details(url_or_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve YouTube video metadata via Monid `/free/youtube/video` (1-hour cache)."""
    cache_key = f"video:{url_or_id}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    payload = _build_payload("/free/youtube/video", url_or_id)
    raw = run_monid_endpoint("/free/youtube/video", payload)
    if not isinstance(raw, dict):
        return None
    vid = str(raw.get("videoId") or raw.get("id") or "")
    out = {
        "id": vid,
        "title": raw.get("title") or "",
        "description": raw.get("description") or "",
        "channel": raw.get("channelName") or raw.get("channel") or raw.get("author") or "",
        "duration": raw.get("duration") or raw.get("lengthSeconds") or 0,
        "views": raw.get("viewCount") or raw.get("views") or 0,
        "thumbnail": raw.get("thumbnail") or (f"https://img.youtube.com/vi/{vid}/hqdefault.jpg" if vid else ""),
        "source": "monid",
    }
    return _cache_set(cache_key, out, ttl_sec=3600)


def get_transcript_words(url_or_id: str) -> List[Dict[str, Any]]:
    """Retrieve timestamped words via Monid `/free/youtube/transcript` (1-hour cache)."""
    cache_key = f"transcript:{url_or_id}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    payload = _build_payload("/free/youtube/transcript", url_or_id)
    raw = run_monid_endpoint("/free/youtube/transcript", payload)
    if not raw:
        return []

    segments = []
    if isinstance(raw, list):
        segments = raw
    elif isinstance(raw, dict):
        segments = (
            raw.get("segments")
            or raw.get("transcript")
            or raw.get("captions")
            or raw.get("items")
            or []
        )

    words: List[Dict[str, Any]] = []
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            text = re.sub(r"\s+", " ", str(seg.get("text") or seg.get("content") or "")).strip()
            if not text:
                continue
            start_raw = seg.get("startMs") if seg.get("startMs") is not None else seg.get("offset")
            if start_raw is not None and float(start_raw) > 1000 and seg.get("start") is None:
                start_sec = float(start_raw) / 1000.0
                dur_sec = float(seg.get("durationMs") or seg.get("duration") or 2000) / 1000.0
            else:
                start_sec = float(seg.get("start") or seg.get("offset") or 0.0)
                dur_sec = float(seg.get("duration") or seg.get("dur") or 2.5)
            end_sec = float(seg.get("end") or (start_sec + max(0.3, dur_sec)))
            parts = text.split()
            per_w_ms = max(80, int(((end_sec - start_sec) * 1000) / max(1, len(parts))))
            base_ms = max(0, int(start_sec * 1000))
            for idx, part in enumerate(parts):
                ws = base_ms + idx * per_w_ms
                we = ws + per_w_ms
                if words and ws < words[-1]["endMs"]:
                    ws = words[-1]["endMs"]
                    we = max(ws + 80, we)
                words.append({"word": part, "startMs": ws, "endMs": we})

    return _cache_set(cache_key, words, ttl_sec=3600)
