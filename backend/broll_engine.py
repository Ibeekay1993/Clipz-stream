"""Clean-room B-Roll fetcher and validator for Clipz Studio.

Supports three sources in priority order with zero-key free fallback:
  1. User-uploaded custom B-roll clip/image (MP4/MOV/WEBM/PNG/JPG) via broll_id
  2. Pexels Video API (free key PEXELS_API_KEY -> crisp vertical/HD MP4 stock)
  3. Pixabay Video API (free key PIXABAY_API_KEY -> HD MP4 stock)
  4. Openverse CC Images API (zero API key required -> sanitized JPEG animated with Ken Burns motion)

All outbound URLs and redirects run under Clipz's thread-scoped SSRF guard and strict byte caps.
"""
from __future__ import annotations

import logging
import os
import re
import uuid
from collections import OrderedDict
import threading
from typing import Optional, Tuple

import requests

try:
    from backend.ssrf_guard import socket_guard_scope, validate_public_http_url
except ImportError:
    from ssrf_guard import socket_guard_scope, validate_public_http_url

logger = logging.getLogger("clipz_broll")

CUSTOM_BROLL_ID_RE = re.compile(r"^broll_[a-f0-9]{12}\.(mp4|mov|webm|png|jpg)$")
MAX_BROLL_VIDEO_BYTES = 25 * 1024 * 1024
MAX_BROLL_IMAGE_BYTES = 8 * 1024 * 1024

_BROLL_MEM_CACHE: "OrderedDict[str, Tuple[str, bool, str]]" = OrderedDict()
_BROLL_MEM_LOCK = threading.Lock()


def normalize_broll_mode(raw: Optional[str]) -> str:
    val = str(raw or "off").strip().lower()
    return val if val in ("off", "auto", "custom") else "off"


def normalize_motion_effect(raw: Optional[str]) -> str:
    val = str(raw or "none").strip().lower()
    return val if val in ("none", "kinetics", "cinematic", "punch") else "none"


def resolve_custom_broll_path(broll_id: Optional[str], broll_dir: str, modal_volume=None) -> Optional[Tuple[str, bool]]:
    clean = str(broll_id or "").strip()
    if not CUSTOM_BROLL_ID_RE.match(clean):
        return None
    path = os.path.join(broll_dir, clean)
    if not os.path.exists(path) and modal_volume:
        try:
            modal_volume.reload()
        except Exception:
            pass
    if not os.path.isfile(path):
        return None
    is_img = clean.lower().endswith((".png", ".jpg"))
    return path, is_img


def _download_checked_asset(media_url: str, dest_path: str, *, max_bytes: int, is_image: bool) -> Optional[str]:
    safe_url = validate_public_http_url(media_url, allow_dns_failure=False)
    if not safe_url.startswith("https://"):
        return None
    total = 0
    with socket_guard_scope(enabled=True):
        with requests.get(
            safe_url,
            stream=True,
            timeout=12,
            allow_redirects=True,
            headers={"User-Agent": "ClipzStudio/1.0 (https://studio.claimspilot.online)"},
        ) as resp:
            if resp.status_code != 200:
                return None
            validate_public_http_url(resp.url, allow_dns_failure=False)
            ctype = str(resp.headers.get("content-type") or "").lower()
            if is_image and not any(t in ctype for t in ("image/jpeg", "image/jpg", "image/png", "image/webp")):
                return None
            if (not is_image) and ("video/" not in ctype and "octet-stream" not in ctype):
                return None
            raw_chunks = []
            with open(dest_path, "wb") as out_f:
                for chunk in resp.iter_content(chunk_size=512 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        return None
                    if is_image:
                        raw_chunks.append(chunk)
                    else:
                        out_f.write(chunk)
    if total < 4_000:
        return None
    if is_image:
        try:
            import cv2
            import numpy as np
            arr = np.frombuffer(b"".join(raw_chunks), dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is None or img.size == 0 or min(img.shape[:2]) < 360:
                return None
            ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok:
                return None
            with open(dest_path, "wb") as jf:
                jf.write(enc.tobytes())
        except Exception:
            return None
    return dest_path


def _search_pexels_video(query: str, orientation: str) -> Optional[str]:
    key = (os.getenv("PEXELS_API_KEY") or "").strip()
    if not key:
        return None
    with socket_guard_scope(enabled=True):
        resp = requests.get(
            "https://api.pexels.com/videos/search",
            params={"query": query, "per_page": "4", "orientation": orientation},
            headers={"Authorization": key, "User-Agent": "ClipzStudio/1.0"},
            timeout=10,
            allow_redirects=False,
        )
    if resp.status_code != 200:
        return None
    for v in (resp.json() or {}).get("videos") or []:
        files = [f for f in (v.get("video_files") or []) if str(f.get("file_type") or "") == "video/mp4" and int(f.get("width") or 0) >= 720]
        files.sort(key=lambda f: int(f.get("width") or 0))
        if files and files[0].get("link"):
            return str(files[0]["link"])
    return None


def _search_pixabay_video(query: str) -> Optional[str]:
    key = (os.getenv("PIXABAY_API_KEY") or "").strip()
    if not key:
        return None
    with socket_guard_scope(enabled=True):
        resp = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": key, "q": query, "per_page": "4", "safesearch": "true"},
            timeout=10,
            allow_redirects=False,
        )
    if resp.status_code != 200:
        return None
    for hit in (resp.json() or {}).get("hits") or []:
        vids = hit.get("videos") or {}
        for tier in ("medium", "large", "small"):
            u = (vids.get(tier) or {}).get("url")
            if u:
                return str(u)
    return None


def _search_openverse_image(query: str) -> Optional[str]:
    with socket_guard_scope(enabled=True):
        resp = requests.get(
            "https://api.openverse.org/v1/images/",
            params={"q": query, "page_size": "6"},
            headers={"User-Agent": "ClipzStudio/1.0 (https://studio.claimspilot.online)"},
            timeout=8,
            allow_redirects=False,
        )
    if resp.status_code != 200:
        return None
    for item in (resp.json() or {}).get("results") or []:
        u = str(item.get("url") or "").strip()
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        if not u.startswith("https://"):
            continue
        if u.lower().endswith((".svg", ".gif")):
            continue
        if max(w, h) >= 720 or (w == 0 and h == 0):
            return u
    return None


def resolve_broll_asset(
    query: str,
    cache_dir: str,
    *,
    broll_mode: str = "off",
    custom_broll_id: str = "",
    custom_topic: str = "",
    broll_dir: str = "",
    aspect_ratio: str = "9:16",
    modal_volume=None,
) -> Optional[Tuple[str, bool, str]]:
    """
    Resolve a verified local B-roll file (video or still image for Ken Burns animation).
    Returns (local_path, is_image_asset, source_label) or None when off/unavailable.
    """
    mode = normalize_broll_mode(broll_mode)
    if mode == "off" and not custom_broll_id:
        return None

    if custom_broll_id and broll_dir:
        found_custom = resolve_custom_broll_path(custom_broll_id, broll_dir, modal_volume=modal_volume)
        if found_custom:
            return found_custom[0], found_custom[1], "custom"

    search_q = re.sub(r"\s+", " ", (custom_topic or query or "").strip())[:80]
    if not search_q:
        return None

    orientation = "portrait" if (aspect_ratio or "9:16") == "9:16" else ("square" if aspect_ratio == "1:1" else "landscape")
    c_key = f"{orientation}:{search_q.lower()}"
    with _BROLL_MEM_LOCK:
        cached = _BROLL_MEM_CACHE.get(c_key)
        if cached and os.path.isfile(cached[0]):
            _BROLL_MEM_CACHE.move_to_end(c_key)
            return cached

    os.makedirs(cache_dir, exist_ok=True)

    # 1. Pexels stock video -> 2. Pixabay stock video -> 3. Openverse zero-key CC photo (Ken Burns animated)
    candidates = []
    try:
        px = _search_pexels_video(search_q, orientation)
        if px:
            candidates.append((px, False, "pexels"))
    except Exception as exc:
        logger.debug("Pexels search note: %s", exc)
    try:
        if not candidates:
            pb = _search_pixabay_video(search_q)
            if pb:
                candidates.append((pb, False, "pixabay"))
    except Exception as exc:
        logger.debug("Pixabay search note: %s", exc)
    try:
        if not candidates:
            ov = _search_openverse_image(search_q)
            if ov:
                candidates.append((ov, True, "openverse"))
    except Exception as exc:
        logger.debug("Openverse search note: %s", exc)

    for url, is_img, src_name in candidates:
        ext = ".jpg" if is_img else ".mp4"
        dest = os.path.join(cache_dir, f"stock_{uuid.uuid4().hex[:10]}{ext}")
        try:
            saved = _download_checked_asset(
                url,
                dest,
                max_bytes=MAX_BROLL_IMAGE_BYTES if is_img else MAX_BROLL_VIDEO_BYTES,
                is_image=is_img,
            )
            if saved and os.path.isfile(saved):
                entry = (saved, is_img, src_name)
                with _BROLL_MEM_LOCK:
                    _BROLL_MEM_CACHE[c_key] = entry
                    _BROLL_MEM_CACHE.move_to_end(c_key)
                    while len(_BROLL_MEM_CACHE) > 32:
                        _BROLL_MEM_CACHE.popitem(last=False)
                return entry
        except Exception as exc:
            logger.debug("B-roll asset download failed (%s): %s", src_name, exc)
            if os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
    return None
