"""Swappable Step-3 YouTube fallback provider for Clipz backend.

Follows the fallback order:
  1. On-device yt-dlp inside the Clipz Android app (free, user's phone IP).
  2. yt-dlp on Modal (uses YTDLP_PROXY if configured, sticky residential session).
  3. Optional external provider via ONE environment variable: YT_FALLBACK_PROVIDER
       - "none" (default — no external calls)
       - "rapidapi" (requires RAPIDAPI_KEY + RAPIDAPI_YT_HOST)
       - "apify" (requires APIFY_API_TOKEN + optional APIFY_YT_ACTOR)
       - "piped" (optional comma-separated PIPED_INSTANCES, best-effort free fallback)

Never scrapes ad-supported websites (SaveFrom, Y2Mate, SnapSave, etc.).
All returned media URLs are validated as public HTTPS before downloading.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import socket
import uuid
from typing import Callable, Optional
from urllib.parse import quote, urlsplit

import requests

logger = logging.getLogger("clipz_youtube_fallback")

DEFAULT_PIPED_INSTANCES = [
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.adminforge.de",
    "https://api.piped.private.coffee",
]
MAX_FALLBACK_MB = max(50, int(os.getenv("MAX_FALLBACK_DOWNLOAD_MB", "1024")))
MAX_FALLBACK_BYTES = MAX_FALLBACK_MB * 1024 * 1024  # 1 GB default (configurable via MAX_FALLBACK_DOWNLOAD_MB)


def active_fallback_provider() -> str:
    provider = (os.getenv("YT_FALLBACK_PROVIDER") or "none").strip().lower()
    if provider not in {"none", "rapidapi", "apify", "piped"}:
        return "none"
    if provider == "rapidapi" and not (
        (os.getenv("RAPIDAPI_KEY") or "").strip()
        and (os.getenv("RAPIDAPI_YT_HOST") or "").strip()
    ):
        return "none"
    if provider == "apify" and not (os.getenv("APIFY_API_TOKEN") or "").strip():
        return "none"
    return provider


def _is_safe_public_https_url(url: str) -> bool:
    try:
        parsed = urlsplit((url or "").strip())
    except Exception:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith((".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            return all(ipaddress.ip_address(i[4][0]).is_global for i in infos)
        except Exception:
            return False


def _stream_download_to_file(media_url: str, dest_path: str, timeout: int = 90) -> str:
    if not _is_safe_public_https_url(media_url):
        raise ValueError("Fallback provider returned a non-public or non-HTTPS media URL.")
    total = 0
    with requests.get(media_url, stream=True, timeout=timeout, allow_redirects=True) as resp:
        resp.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_FALLBACK_BYTES:
                    raise ValueError(f"Fallback media exceeds the {MAX_FALLBACK_MB} MB safety limit.")
                f.write(chunk)
    if total < 10_000:
        raise ValueError("Fallback download returned an empty or invalid media file.")
    return dest_path


def _extract_rapidapi_url(youtube_url: str, video_id: Optional[str]) -> Optional[str]:
    key = (os.getenv("RAPIDAPI_KEY") or "").strip()
    host = (os.getenv("RAPIDAPI_YT_HOST") or "").strip()
    endpoint = (os.getenv("RAPIDAPI_YT_ENDPOINT") or "/dl").strip()
    if not endpoint.startswith("/"):
        endpoint = "/" + endpoint
    params = {"id": video_id} if video_id and endpoint == "/dl" else {"url": youtube_url}
    resp = requests.get(
        f"https://{host}{endpoint}",
        headers={"x-rapidapi-key": key, "x-rapidapi-host": host},
        params=params,
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        if isinstance(data.get("link"), str) and data["link"].startswith("https://"):
            return data["link"]
        if isinstance(data.get("url"), str) and data["url"].startswith("https://"):
            return data["url"]
        for key_name in ("formats", "adaptiveFormats", "items", "videos"):
            entries = data.get(key_name)
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and isinstance(entry.get("url"), str) and entry["url"].startswith("https://"):
                        return entry["url"]
    return None


def _extract_apify_url(youtube_url: str) -> Optional[str]:
    token = (os.getenv("APIFY_API_TOKEN") or "").strip()
    actor = (os.getenv("APIFY_YT_ACTOR") or "streamers~youtube-video-downloader").strip()
    resp = requests.post(
        f"https://api.apify.com/v2/acts/{quote(actor, safe='~_-')}/run-sync-get-dataset-items",
        params={"token": token},
        json={"startUrls": [{"url": youtube_url}], "urls": [youtube_url], "maxItems": 1},
        timeout=90,
    )
    resp.raise_for_status()
    items = resp.json()
    if isinstance(items, list) and items:
        first = items[0] if isinstance(items[0], dict) else {}
        for field_name in ("downloadUrl", "videoUrl", "mediaUrl", "url"):
            val = first.get(field_name)
            if isinstance(val, str) and val.startswith("https://") and "youtube.com" not in val:
                return val
    return None


def _extract_piped_url(video_id: str, audio_only: bool = False) -> Optional[str]:
    if not video_id:
        return None
    raw_list = (os.getenv("PIPED_INSTANCES") or "").strip()
    instances = [i.strip().rstrip("/") for i in raw_list.split(",") if i.strip()] or DEFAULT_PIPED_INSTANCES
    for base in instances:
        if not _is_safe_public_https_url(base):
            continue
        try:
            resp = requests.get(f"{base}/streams/{quote(video_id)}", timeout=12)
            if resp.status_code != 200:
                continue
            data = resp.json()
            streams = (data.get("audioStreams") if audio_only else data.get("videoStreams")) or []
            # Prefer non-videoOnly MP4 streams when fetching video, or highest bitrate audio
            if not audio_only:
                muxed = [s for s in streams if not s.get("videoOnly") and "mp4" in str(s.get("mimeType", "")).lower()]
                streams = muxed or streams
            for s in streams:
                u = s.get("url")
                if isinstance(u, str) and u.startswith("https://"):
                    return u
        except Exception as exc:
            logger.debug("Piped instance %s failed: %s", base, exc)
    return None


def resolve_fallback_media_url(
    youtube_url: str,
    video_id: Optional[str] = None,
    audio_only: bool = False,
    provider_override: Optional[str] = None,
) -> Optional[str]:
    """Resolve a direct HTTPS media URL from the configured Step-3 fallback provider."""
    provider = (provider_override or active_fallback_provider()).strip().lower()
    if provider == "none":
        return None
    try:
        if provider == "rapidapi":
            return _extract_rapidapi_url(youtube_url, video_id)
        if provider == "apify":
            return _extract_apify_url(youtube_url)
        if provider == "piped":
            return _extract_piped_url(video_id or "", audio_only=audio_only)
    except Exception as exc:
        logger.warning("YouTube fallback provider '%s' failed: %s", provider, exc)
    return None


def download_via_fallback(
    youtube_url: str,
    out_dir: str,
    video_id: Optional[str] = None,
    audio_only: bool = False,
    downloader: Optional[Callable[[str, str], str]] = None,
) -> Optional[str]:
    """Try downloading a YouTube video/audio file through the active Step-3 provider."""
    provider = active_fallback_provider()
    if provider == "none":
        return None
    media_url = resolve_fallback_media_url(youtube_url, video_id=video_id, audio_only=audio_only, provider_override=provider)
    if not media_url:
        return None
    os.makedirs(out_dir, exist_ok=True)
    ext = ".m4a" if audio_only else ".mp4"
    dest = os.path.join(out_dir, f"yt_fb_{uuid.uuid4().hex[:8]}{ext}")
    fn = downloader or _stream_download_to_file
    try:
        return fn(media_url, dest)
    except Exception as exc:
        logger.warning("Fallback stream download failed (%s): %s", provider, exc)
        if os.path.exists(dest):
            try:
                os.unlink(dest)
            except OSError:
                pass
        return None
