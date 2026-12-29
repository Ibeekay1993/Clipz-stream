"""Clean-room B-Roll fetcher and validator for Clipz Studio.

Supports three sources in priority order with zero-key free fallback:
  1. User-uploaded custom B-roll clip/image (MP4/MOV/WEBM/PNG/JPG) via broll_id
  2. Pexels Video API (free key PEXELS_API_KEY -> crisp vertical/HD MP4 stock)
  3. Pixabay Video API (free key PIXABAY_API_KEY -> HD MP4 stock)
  4. Openverse CC Images API (zero API key required -> sanitized JPEG animated with Ken Burns motion)

All outbound URLs and redirects run under Clipz's thread-scoped SSRF guard and strict byte caps.
"""
from __future__ import annotations

import concurrent.futures
import logging
import os
import re
import uuid
from collections import OrderedDict
import threading
from typing import Dict, List, Optional, Tuple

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


def _search_wikimedia_media(query: str) -> Optional[Tuple[str, bool]]:
    with socket_guard_scope(enabled=True):
        resp = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{query} filetype:bitmap|video",
                "gsrnamespace": "6",
                "gsrlimit": "6",
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "format": "json",
            },
            headers={"User-Agent": "ClipzStudio/1.0 (https://studio.claimspilot.online)"},
            timeout=8,
            allow_redirects=False,
        )
    if resp.status_code != 200:
        return None
    pages = (resp.json() or {}).get("query", {}).get("pages") or {}
    vid_pick = None
    img_pick = None
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        u = str(info.get("url") or "").strip()
        mime = str(info.get("mime") or "").lower()
        w = int(info.get("width") or 0)
        h = int(info.get("height") or 0)
        size = int(info.get("size") or 0)
        if not u.startswith("https://"):
            continue
        if ("video/mp4" in mime or "video/webm" in mime) and (0 < size <= MAX_BROLL_VIDEO_BYTES) and not vid_pick:
            vid_pick = (u, False)
        elif mime in ("image/jpeg", "image/png", "image/webp") and max(w, h) >= 720 and not img_pick:
            img_pick = (u, True)
    return vid_pick or img_pick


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

    # 1. Pexels stock video -> 2. Pixabay stock video -> 3. Wikimedia video/photo -> 4. Openverse photo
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
            wm = _search_wikimedia_media(search_q)
            if wm:
                candidates.append((wm[0], wm[1], "wikimedia"))
    except Exception as exc:
        logger.debug("Wikimedia search note: %s", exc)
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


def resolve_broll_cutaways(
    broll_cues: Optional[List[dict]],
    default_query: str,
    cache_dir: str,
    *,
    clip_dur: float,
    broll_mode: str = "off",
    custom_broll_id: str = "",
    custom_topic: str = "",
    broll_dir: str = "",
    aspect_ratio: str = "9:16",
    modal_volume=None,
) -> List[Dict[str, object]]:
    """
    Resolve up to 2 spaced, speech-timed B-roll cutaways inside [2.2s, clip_dur - 1.5s].
    Zero-key free sources (Wikimedia video/photo + Openverse) work automatically unless keys/custom media are supplied.
    """
    mode = normalize_broll_mode(broll_mode)
    if (mode == "off" and not custom_broll_id) or clip_dur < 6.5:
        return []

    if custom_broll_id or custom_topic:
        single = resolve_broll_asset(
            custom_topic or default_query,
            cache_dir,
            broll_mode="custom" if mode == "off" else mode,
            custom_broll_id=custom_broll_id,
            custom_topic=custom_topic,
            broll_dir=broll_dir,
            aspect_ratio=aspect_ratio,
            modal_volume=modal_volume,
        )
        if not single:
            return []
        st = round(min(3.4, max(2.2, clip_dur * 0.22)), 2)
        dur = round(min(3.4, max(0.0, clip_dur - st - 1.2)), 2)
        if dur < 1.8:
            return []
        return [{"path": single[0], "is_image": bool(single[1]), "source": single[2], "start_sec": st, "dur_sec": dur}]

    normalized_cues: List[Dict[str, object]] = []
    if isinstance(broll_cues, list):
        for item in broll_cues:
            if not isinstance(item, dict):
                continue
            q = re.sub(r"\s+", " ", str(item.get("query") or "").strip())[:80]
            if not q:
                continue
            try:
                off = float(item.get("offsetSec", 3.2) or 3.2)
            except (TypeError, ValueError):
                off = 3.2
            try:
                dur = float(item.get("durationSec", 2.8) or 2.8)
            except (TypeError, ValueError):
                dur = 2.8
            off = round(max(2.2, min(clip_dur - 3.2, off)), 2)
            dur = round(max(2.0, min(3.4, dur, clip_dur - off - 1.2)), 2)
            if dur < 1.8:
                continue
            if normalized_cues and abs(off - float(normalized_cues[-1]["start_sec"])) < 5.5:
                continue
            normalized_cues.append({"query": q, "start_sec": off, "dur_sec": dur})
            if len(normalized_cues) >= 2:
                break

    if not normalized_cues and default_query:
        st = round(min(3.5, max(2.2, clip_dur * 0.24)), 2)
        dur = round(min(3.2, max(0.0, clip_dur - st - 1.2)), 2)
        if dur >= 1.8:
            normalized_cues.append({"query": default_query, "start_sec": st, "dur_sec": dur})

    if not normalized_cues:
        return []

    def _fetch_one(cue: Dict[str, object]) -> Optional[Dict[str, object]]:
        res = resolve_broll_asset(
            str(cue["query"]),
            cache_dir,
            broll_mode=mode,
            broll_dir=broll_dir,
            aspect_ratio=aspect_ratio,
            modal_volume=modal_volume,
        )
        if not res:
            return None
        return {
            "path": res[0],
            "is_image": bool(res[1]),
            "source": res[2],
            "start_sec": cue["start_sec"],
            "dur_sec": cue["dur_sec"],
        }

    if len(normalized_cues) == 1:
        one = _fetch_one(normalized_cues[0])
        return [one] if one else []

    out: List[Dict[str, object]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_fetch_one, c) for c in normalized_cues]
        for f in futs:
            try:
                hit = f.result(timeout=18)
                if hit:
                    out.append(hit)
            except Exception:
                pass
    out.sort(key=lambda item: float(item["start_sec"]))
    return out
