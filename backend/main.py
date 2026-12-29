from __future__ import annotations
from collections import OrderedDict
import html
import os, re, uuid, time, subprocess, shutil, json, tempfile, requests
from dataclasses import dataclass, field
from typing import List, Tuple, Dict, Optional, Any
from enum import Enum
import threading
import copy
from urllib.parse import parse_qs, urlencode, urlsplit
import logging
import concurrent.futures
import yt_dlp
from yt_dlp.utils import download_range_func

from fastapi import FastAPI, HTTPException, Request, File, UploadFile, Form, BackgroundTasks, Body
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()

# External APIs
from groq import Groq
from supabase import create_client, Client

try:
    from backend.ssrf_guard import socket_guard_scope, validate_public_http_url
except ImportError:
    from ssrf_guard import socket_guard_scope, validate_public_http_url

try:
    from backend import monid_api
except ImportError:
    import monid_api

try:
    from backend import broll_engine
except ImportError:
    import broll_engine

try:
    from backend.groq_models import parse_json_object, resolve_groq_chat_models, strip_reasoning_blocks
except ImportError:
    from groq_models import parse_json_object, resolve_groq_chat_models, strip_reasoning_blocks

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("backend_core")

app = FastAPI(title="Clipz-Stream Backend")

_DEFAULT_ALLOWED_ORIGINS = [
    "https://clipzstream.netlify.app",
    "https://clipz.claimspilot.online",
    "https://studio.claimspilot.online",
    "http://localhost:3000",
    "http://localhost:4173",
    "http://localhost:5173",
    "http://localhost:8000",
    "http://127.0.0.1:4173",
    "http://127.0.0.1:8000",
]
_extra_origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
ALLOWED_ORIGINS = list(dict.fromkeys(_DEFAULT_ALLOWED_ORIGINS + _extra_origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept"],
    expose_headers=["Content-Disposition"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# In-memory sliding-window rate limiter & daily quota guardrails (with automatic stale-key eviction)
_RATE_LIMIT_BUCKETS: Dict[str, List[float]] = {}
_RATE_LIMIT_LOCK = threading.Lock()
_LAST_BUCKET_SWEEP_TS = 0.0
_LAST_STORAGE_SWEEP_TS = 0.0
_STORAGE_SWEEP_LOCK = threading.Lock()
ALLOWED_UPLOAD_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "1024")) * 1024 * 1024
GUEST_DAILY_CLIP_LIMIT = int(os.getenv("GUEST_DAILY_CLIP_LIMIT", "5"))
USER_DAILY_CLIP_LIMIT = int(os.getenv("USER_DAILY_CLIP_LIMIT", "25"))
GUEST_DAILY_DOWNLOAD_LIMIT = int(os.getenv("GUEST_DAILY_DOWNLOAD_LIMIT", "25"))
USER_DAILY_DOWNLOAD_LIMIT = int(os.getenv("USER_DAILY_DOWNLOAD_LIMIT", "100"))
FREE_GUEST_DAILY_MINUTES = int(os.getenv("FREE_GUEST_DAILY_MINUTES", "90"))
FREE_USER_DAILY_MINUTES = int(os.getenv("FREE_USER_DAILY_MINUTES", "240"))
LOCAL_STORAGE_TTL_SECONDS = int(os.getenv("CLIPZ_LOCAL_TTL_HOURS", "24")) * 3600


def _client_ip(request: Optional[Request]) -> str:
    if not request:
        return "unknown"
    # The first X-Forwarded-For entry is client-controlled. With N trusted proxy hops,
    # the real client IP is the Nth entry from the right.
    parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if parts:
        hops = max(int(os.getenv("TRUSTED_PROXY_HOPS", "1")), 1)
        return parts[max(len(parts) - hops, 0)]
    return request.client.host if request.client else "unknown"


def _sweep_rate_limit_buckets_locked(now: float) -> None:
    global _LAST_BUCKET_SWEEP_TS
    if now - _LAST_BUCKET_SWEEP_TS < 300:
        return
    _LAST_BUCKET_SWEEP_TS = now
    stale_cutoff = now - 86400
    for k in list(_RATE_LIMIT_BUCKETS.keys()):
        kept = [ts for ts in _RATE_LIMIT_BUCKETS[k] if ts > stale_cutoff]
        if kept:
            _RATE_LIMIT_BUCKETS[k] = kept
        else:
            del _RATE_LIMIT_BUCKETS[k]


def enforce_rate_limit(request: Optional[Request], bucket: str, max_requests: int, window_seconds: int = 60) -> None:
    ip = _client_ip(request)
    key = f"{bucket}:{ip}"
    now = time.time()
    cutoff = now - window_seconds
    with _RATE_LIMIT_LOCK:
        _sweep_rate_limit_buckets_locked(now)
        hits = [ts for ts in _RATE_LIMIT_BUCKETS.get(key, []) if ts > cutoff]
        if len(hits) >= max_requests:
            raise HTTPException(
                status_code=429,
                detail="Too many requests. Please wait a moment and try again.",
                headers={"Retry-After": str(window_seconds)},
            )
        hits.append(now)
        _RATE_LIMIT_BUCKETS[key] = hits


def enforce_daily_quota(
    request: Optional[Request],
    bucket: str,
    user_id: Optional[str] = None,
    guest_limit: int = GUEST_DAILY_CLIP_LIMIT,
    user_limit: int = USER_DAILY_CLIP_LIMIT,
) -> int:
    """Protect free-tier compute from abuse while giving signed-in creators higher daily limits."""
    limit = user_limit if user_id else guest_limit
    actor = f"user:{user_id}" if user_id else f"ip:{_client_ip(request)}"
    key = f"daily:{bucket}:{actor}"
    now = time.time()
    cutoff = now - 86400
    with _RATE_LIMIT_LOCK:
        _sweep_rate_limit_buckets_locked(now)
        hits = [ts for ts in _RATE_LIMIT_BUCKETS.get(key, []) if ts > cutoff]
        if len(hits) >= limit:
            hint = (
                "Sign in free for a higher daily allowance."
                if not user_id
                else "Your 24-hour allowance resets automatically."
            )
            raise HTTPException(
                status_code=429,
                detail=f"Daily {bucket} limit reached ({limit}/24h). {hint}",
                headers={"Retry-After": "3600"},
            )
        hits.append(now)
        _RATE_LIMIT_BUCKETS[key] = hits
        return max(0, limit - len(hits))


def enforce_minute_quota(
    request: Optional[Request],
    user_id: Optional[str] = None,
    duration_sec: float = 0.0,
    guest_minutes: int = FREE_GUEST_DAILY_MINUTES,
    user_minutes: int = FREE_USER_DAILY_MINUTES,
) -> int:
    """Meter free-tier usage by source minutes without adding paywalls during testing."""
    import math
    mins = max(1, int(math.ceil(max(0.0, float(duration_sec or 0.0)) / 60.0))) if duration_sec else 1
    limit = user_minutes if user_id else guest_minutes
    actor = f"user:{user_id}" if user_id else f"ip:{_client_ip(request)}"
    key = f"daily:minutes:{actor}"
    now = time.time()
    cutoff = now - 86400
    with _RATE_LIMIT_LOCK:
        _sweep_rate_limit_buckets_locked(now)
        kept = [ts for ts in _RATE_LIMIT_BUCKETS.get(key, []) if ts > cutoff]
        if len(kept) + mins > limit:
            hint = (
                f"Sign in free for up to {user_minutes} minutes every 24h."
                if not user_id
                else "Your 24-hour free minute allowance resets automatically."
            )
            raise HTTPException(
                status_code=429,
                detail=f"Free daily video budget reached ({limit} mins/24h). {hint}",
                headers={"Retry-After": "3600"},
            )
        kept.extend([now] * mins)
        _RATE_LIMIT_BUCKETS[key] = kept
        return max(0, limit - len(kept))


def cleanup_stale_storage_files(
    dirs: Optional[List[str]] = None,
    max_age_seconds: int = LOCAL_STORAGE_TTL_SECONDS,
) -> int:
    """Remove expired temporary media files so Modal volume & container disk stay lean."""
    target_dirs = dirs if dirs is not None else [RAW_UPLOADS_DIR, CLIPS_DIR, DOWNLOADS_DIR]
    now = time.time()
    removed = 0
    for d in target_dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            for entry in os.scandir(d):
                if not entry.is_file():
                    continue
                try:
                    if now - entry.stat().st_mtime > max_age_seconds:
                        os.unlink(entry.path)
                        removed += 1
                except OSError:
                    pass
        except OSError:
            pass
    if removed > 0:
        logger.info("Storage TTL sweeper removed %d expired temporary file(s).", removed)
        if modal_volume:
            try:
                modal_volume.commit()
            except Exception:
                pass
    return removed


def maybe_schedule_storage_sweep() -> None:
    global _LAST_STORAGE_SWEEP_TS
    now = time.time()
    with _STORAGE_SWEEP_LOCK:
        if now - _LAST_STORAGE_SWEEP_TS < 900:
            return
        _LAST_STORAGE_SWEEP_TS = now
    threading.Thread(target=cleanup_stale_storage_files, daemon=True).start()


# Cloudflare R2 Configuration (optional — 10GB free, $0 egress when configured in Modal clipz-secrets)
R2_ENDPOINT_URL = (os.getenv("R2_ENDPOINT_URL") or "").strip()
R2_ACCESS_KEY_ID = (os.getenv("R2_ACCESS_KEY_ID") or "").strip()
R2_SECRET_ACCESS_KEY = (os.getenv("R2_SECRET_ACCESS_KEY") or "").strip()
R2_BUCKET_NAME = (os.getenv("R2_BUCKET_NAME") or "clipz-clips").strip()
R2_PUBLIC_BASE_URL = (os.getenv("R2_PUBLIC_BASE_URL") or "").strip().rstrip("/")


def make_clip_poster(mp4_path: str) -> Optional[str]:
    """Write <clip>.jpg beside <clip>.mp4 (fast input seek). Used as the card poster in the app."""
    try:
        jpg_path = os.path.splitext(mp4_path)[0] + ".jpg"
        if os.path.exists(jpg_path):
            return jpg_path
        ffmpeg_bin = resolve_media_binary("FFMPEG_BINARY", "ffmpeg")
        subprocess.run(
            [ffmpeg_bin, "-y", "-ss", "0.5", "-i", mp4_path, "-frames:v", "1",
             "-vf", "scale=540:-2:flags=fast_bilinear", "-q:v", "5", jpg_path],
            check=True, capture_output=True, timeout=20,
        )
        return jpg_path if os.path.exists(jpg_path) else None
    except Exception as e:
        logger.warning(f"Clip poster generation skipped: {e}")
        return None


def upload_clip_to_r2(local_path: str, folder: str = "guest") -> Optional[str]:
    """Upload a rendered MP4 clip and poster thumbnail concurrently to Cloudflare R2."""
    poster_path = make_clip_poster(local_path)
    if not (R2_ENDPOINT_URL and R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY and R2_BUCKET_NAME and R2_PUBLIC_BASE_URL):
        return None
    try:
        import boto3
        s3 = boto3.client(
            "s3",
            endpoint_url=R2_ENDPOINT_URL,
            aws_access_key_id=R2_ACCESS_KEY_ID,
            aws_secret_access_key=R2_SECRET_ACCESS_KEY,
            region_name="auto",
        )
        clean_folder = folder.strip("/")
        object_key = f"{clean_folder}/{os.path.basename(local_path)}"

        def _upload_mp4():
            s3.upload_file(local_path, R2_BUCKET_NAME, object_key, ExtraArgs={"ContentType": "video/mp4"})

        def _upload_poster():
            if poster_path and os.path.exists(poster_path):
                s3.upload_file(
                    poster_path,
                    R2_BUCKET_NAME,
                    f"{clean_folder}/{os.path.basename(poster_path)}",
                    ExtraArgs={"ContentType": "image/jpeg"},
                )

        if poster_path and os.path.exists(poster_path):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f_mp4 = pool.submit(_upload_mp4)
                f_jpg = pool.submit(_upload_poster)
                f_mp4.result()
                try:
                    f_jpg.result()
                except Exception as pe:
                    logger.warning(f"Clip poster upload skipped: {pe}")
        else:
            _upload_mp4()
        return f"{R2_PUBLIC_BASE_URL}/{object_key}"
    except Exception as e:
        logger.warning(f"Cloudflare R2 clip upload error: {e}")
        return None


def upload_downloaded_media_to_r2(local_path: str, download_filename: str) -> Optional[str]:
    """Upload fetched downloader MP4/MP3 to Cloudflare R2 with Content-Disposition attachment for edge speed ($0 egress)."""
    if not (R2_ENDPOINT_URL and R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY and R2_BUCKET_NAME and R2_PUBLIC_BASE_URL):
        return None
    if not local_path or not os.path.exists(local_path):
        return None
    try:
        import boto3
        s3 = boto3.client(
            "s3",
            endpoint_url=R2_ENDPOINT_URL,
            aws_access_key_id=R2_ACCESS_KEY_ID,
            aws_secret_access_key=R2_SECRET_ACCESS_KEY,
            region_name="auto",
        )
        object_key = f"downloads/{os.path.basename(local_path)}"
        ext = os.path.splitext(local_path)[1].lower()
        content_type = "audio/mpeg" if ext == ".mp3" else "video/mp4"
        safe_dl_name = re.sub(r"[^a-zA-Z0-9_.\-]", "_", download_filename or os.path.basename(local_path)) or "clipz_video.mp4"
        s3.upload_file(
            local_path,
            R2_BUCKET_NAME,
            object_key,
            ExtraArgs={
                "ContentType": content_type,
                "ContentDisposition": f'attachment; filename="{safe_dl_name}"',
            },
        )
        return f"{R2_PUBLIC_BASE_URL}/{object_key}"
    except Exception as e:
        logger.warning(f"Cloudflare R2 downloader upload error: {e}")
        return None


def validate_allowed_storage_download_url(raw_url: str) -> str:
    """Restrict /api/download external proxy strictly to configured Supabase or Cloudflare R2 hosts (SSRF defense)."""
    import ipaddress
    import socket

    parsed = urlsplit((raw_url or "").strip())
    if parsed.scheme != "https":
        raise HTTPException(400, "Only HTTPS storage URLs are allowed for proxy downloads.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    allowed_hosts = {
        h for h in [
            (urlsplit(SUPABASE_URL or "").hostname or "").strip().lower().rstrip("."),
            (urlsplit(R2_PUBLIC_BASE_URL or "").hostname or "").strip().lower().rstrip("."),
        ] if h
    }
    if not allowed_hosts or host not in allowed_hosts:
        raise HTTPException(400, "External download proxy only permits configured Clipz storage URLs.")
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip_obj = ipaddress.ip_address(info[4][0])
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                raise HTTPException(400, "Storage host resolved to a non-public address.")
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(502, "Could not resolve storage host.") from exc
    return raw_url.strip()


def validate_render_source_target(raw_source: str) -> str:
    """Validate render source is either a safe public media URL or a file strictly inside RAW_UPLOADS_DIR."""
    cleaned = (raw_source or "").strip()
    if not cleaned:
        raise HTTPException(400, "Render source cannot be empty.")
    if cleaned.startswith(("http://", "https://")):
        return validate_public_media_url(cleaned)
    abs_uploads = os.path.abspath(RAW_UPLOADS_DIR)
    abs_target = os.path.abspath(cleaned)
    if not abs_target.startswith(abs_uploads + os.sep) or not os.path.isfile(abs_target):
        raise HTTPException(400, "Invalid render source path.")
    return abs_target

try:
    from backend.creator_api import router as creator_router
except ImportError:
    from creator_api import router as creator_router
app.include_router(creator_router)

try:
    from backend.social_publish import router as social_publish_router
except ImportError:
    from social_publish import router as social_publish_router
app.include_router(social_publish_router)

# Storage Configuration
_STORAGE_ROOT = os.getenv("CLIPZ_STORAGE_DIR")
if not _STORAGE_ROOT and os.path.exists("/root/storage"):
    _STORAGE_ROOT = "/root/storage"

RAW_UPLOADS_DIR = os.path.join(_STORAGE_ROOT, "raw_uploads") if _STORAGE_ROOT else "raw_uploads"
CLIPS_DIR = os.path.join(_STORAGE_ROOT, "clips") if _STORAGE_ROOT else "clips"
DOWNLOADS_DIR = os.path.join(_STORAGE_ROOT, "downloads") if _STORAGE_ROOT else "downloads"
BRAND_LOGOS_DIR = os.path.join(_STORAGE_ROOT, "brand_logos") if _STORAGE_ROOT else "brand_logos"
BROLL_DIR = os.path.join(_STORAGE_ROOT, "broll") if _STORAGE_ROOT else "broll"
os.makedirs(RAW_UPLOADS_DIR, exist_ok=True)
os.makedirs(CLIPS_DIR, exist_ok=True)
os.makedirs(DOWNLOADS_DIR, exist_ok=True)
os.makedirs(BRAND_LOGOS_DIR, exist_ok=True)
os.makedirs(BROLL_DIR, exist_ok=True)

# Supabase Initialization
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY) if SUPABASE_URL and SUPABASE_KEY else None

def cleanup_expired_files(directories: List[str], max_age_seconds: float = 1800):
    now = time.time()
    for directory in directories:
        if not os.path.exists(directory): continue
        for fname in os.listdir(directory):
            fpath = os.path.join(directory, fname)
            try:
                if os.path.isfile(fpath) and (now - os.path.getmtime(fpath)) > max_age_seconds:
                    os.remove(fpath)
            except Exception as e:
                logger.warning(f"Failed to delete {fpath}: {e}")

def resolve_media_binary(env_name: str, executable: str) -> str:
    configured = os.getenv(env_name)
    if configured:
        return configured
    return shutil.which(executable) or executable

def render_quality_args() -> List[str]:
    """HD x264 defaults tuned for sharp social clips (veryfast keeps deblocking/CABAC/B-frames on)."""
    preset = os.getenv("CLIP_RENDER_PRESET", "veryfast").strip() or "veryfast"
    crf = os.getenv("CLIP_RENDER_CRF", "19").strip() or "19"
    return [
        "-c:v", "libx264",
        "-preset", preset,
        "-crf", crf,
        "-profile:v", "high",
        "-level", "4.2",
        "-x264-params", "keyint=60:min-keyint=30:scenecut=40",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-maxrate", os.getenv("CLIP_RENDER_MAXRATE", "10M"),
        "-bufsize", os.getenv("CLIP_RENDER_BUFSIZE", "20M"),
    ]

def quality_frame_filter(crop_x_expr: str = "(in_w-out_w)/2", aspect_ratio: str = "9:16") -> str:
    """Create a crisp 9:16 (1080x1920), 1:1 (1080x1080), or 16:9 frame using lanczos scaling and subtle sharpening."""
    ratio = (aspect_ratio or "9:16").strip()
    if ratio == "1:1":
        return (
            "setpts=PTS-STARTPTS,"
            f"crop=w='min(iw,ih)':h='min(iw,ih)':x='{crop_x_expr}':y='(ih-oh)/2',"
            "scale=1080:1080:flags=lanczos,"
            "unsharp=5:5:0.75:5:5:0.0,"
            "setsar=1"
        )
    if ratio == "16:9":
        return (
            "setpts=PTS-STARTPTS,"
            "crop=w='min(iw,ih*16/9)':h='min(ih,iw*9/16)':x='(iw-ow)/2':y='(ih-oh)/2',"
            "scale=w='min(1920,iw)':h='min(1080,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
            "setsar=1"
        )
    return (
        "setpts=PTS-STARTPTS,"
        f"crop=w='min(iw,ih*9/16)':h='min(ih,iw*16/9)':x='{crop_x_expr}':y='(ih-oh)/2',"
        "scale=1080:1920:flags=lanczos,"
        "unsharp=5:5:0.75:5:5:0.0,"
        "setsar=1"
    )


def vertical_quality_filter(crop_x_expr: str = "(in_w-out_w)/2") -> str:
    return quality_frame_filter(crop_x_expr=crop_x_expr, aspect_ratio="9:16")

def worker_loop(directories, max_age, interval):
    while True:
        cleanup_expired_files(directories, max_age)
        time.sleep(interval)

@app.on_event("startup")
async def startup_event():
    # Guest work remains on Modal volume for 24 hours; signed-in clips are copied to Supabase Storage.
    threading.Thread(target=worker_loop, args=([CLIPS_DIR, RAW_UPLOADS_DIR, DOWNLOADS_DIR], 86400, 3600), daemon=True).start()
    if not supabase:
        logger.warning("Supabase credentials not found. Clips will be served locally instead of CDN.")

# ============================================================================
# TIER 1: INGESTION & STORAGE LAYER
# ============================================================================
class ProcessRequest(BaseModel):
    url: str
    num_clips: int = 3
    clip_duration: Optional[str] = "auto"
    aspect_ratio: Optional[str] = "9:16"
    tracking_mode: Optional[str] = "smart"
    burn_captions: bool = True
    caption_style: Optional[str] = "neon"
    trim_mode: Optional[str] = "natural"
    subtitle_language: Optional[str] = "auto"
    brand_logo_id: Optional[str] = ""
    brand_accent: Optional[str] = ""
    motion_effect: Optional[str] = "kinetics"
    broll_mode: Optional[str] = "off"
    broll_topic: Optional[str] = ""
    broll_id: Optional[str] = ""
    user_id: Optional[str] = None
    live_duration_sec: int = 120
    start_sec: Optional[float] = None
    end_sec: Optional[float] = None

class RenderRequest(BaseModel):
    url: str
    clips: List[dict]
    aspect_ratio: Optional[str] = "9:16"
    tracking_mode: Optional[str] = "smart"
    burn_captions: bool = True
    caption_style: Optional[str] = "neon"
    trim_mode: Optional[str] = "natural"
    subtitle_language: Optional[str] = "auto"
    brand_logo_id: Optional[str] = ""
    brand_accent: Optional[str] = ""
    motion_effect: Optional[str] = "kinetics"
    broll_mode: Optional[str] = "off"
    broll_topic: Optional[str] = ""
    broll_id: Optional[str] = ""
    user_id: Optional[str] = None

class AuthRequest(BaseModel):
    email: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str

class IngestionBlockedError(Exception):
    """Raised when YouTube refuses the download (bot check / login wall / geo-block)."""
    pass

def supabase_auth_url(path: str) -> str:
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise HTTPException(503, "Supabase is not configured on this server.")
    return f"{SUPABASE_URL.rstrip('/')}/auth/v1/{path.lstrip('/')}"

def compact_auth_response(payload: dict) -> dict:
    user = payload.get("user") or {}
    session = payload.get("session") or payload
    return {
        "user_id": user.get("id"),
        "email": user.get("email"),
        "access_token": session.get("access_token"),
        "refresh_token": session.get("refresh_token"),
        "expires_at": session.get("expires_at"),
        "message": "Check your email to confirm your account." if user and not session.get("access_token") else "Authenticated.",
    }

def get_bearer_token(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization", "") if request else ""
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    return None

def verify_request_user(request: Request, claimed_user_id: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    token = get_bearer_token(request)
    if claimed_user_id and not token:
        raise HTTPException(401, "Login token is required when user_id is provided.")
    if not token:
        return None, None
    try:
        res = requests.get(
            supabase_auth_url("user"),
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {token}"},
            timeout=20,
        )
        if res.status_code >= 400:
            raise HTTPException(401, "Invalid or expired login session.")
        user = res.json()
        user_id = user.get("id")
        if claimed_user_id and user_id and claimed_user_id != user_id:
            raise HTTPException(403, "Authenticated user does not match request user_id.")
        return user_id, token
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"Supabase token verification failed: {e}")
        raise HTTPException(401, "Could not verify login session.")

def read_auth_user(access_token: str) -> dict:
    res = requests.get(
        supabase_auth_url("user"),
        headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {access_token}"},
        timeout=20,
    )
    if res.status_code >= 400:
        raise HTTPException(401, "Invalid or expired login session.")
    return res.json()

_LOGIN_FAILURES: Dict[str, List[float]] = {}
_LOGIN_LOCK = threading.Lock()
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_signup_credentials(email: str, password: str) -> Tuple[str, str]:
    clean_email = (email or "").strip().lower()
    if not clean_email or len(clean_email) > 254 or not _EMAIL_RE.match(clean_email):
        raise HTTPException(400, "Please enter a valid email address.")
    if not password or len(password) < 8 or len(password) > 128:
        raise HTTPException(400, "Password must be between 8 and 128 characters.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise HTTPException(400, "Password must include at least one letter and one number.")
    return clean_email, password


def validate_oauth_redirect(redirect_to: Optional[str]) -> str:
    default_url = "https://studio.claimspilot.online/"
    if not redirect_to:
        return default_url
    cleaned = redirect_to.strip()
    parsed = urlsplit(cleaned)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin in ALLOWED_ORIGINS:
        return cleaned
    return default_url


def _check_login_lockout(ip: str, email: str) -> None:
    key = f"{ip}:{email}"
    now = time.time()
    cutoff = now - 900  # 15-minute brute-force window
    with _LOGIN_LOCK:
        fails = [ts for ts in _LOGIN_FAILURES.get(key, []) if ts > cutoff]
        if fails:
            _LOGIN_FAILURES[key] = fails
        elif key in _LOGIN_FAILURES:
            del _LOGIN_FAILURES[key]
        if len(fails) >= 5:
            raise HTTPException(
                429,
                "Too many failed sign-in attempts. Please wait 15 minutes and try again.",
                headers={"Retry-After": "900"},
            )


def _record_login_failure(ip: str, email: str) -> None:
    key = f"{ip}:{email}"
    now = time.time()
    cutoff = now - 900
    with _LOGIN_LOCK:
        fails = [ts for ts in _LOGIN_FAILURES.get(key, []) if ts > cutoff]
        fails.append(now)
        _LOGIN_FAILURES[key] = fails


def _clear_login_failures(ip: str, email: str) -> None:
    key = f"{ip}:{email}"
    with _LOGIN_LOCK:
        _LOGIN_FAILURES.pop(key, None)


_AUTH_PROVIDERS_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_AUTH_PROVIDERS_LOCK = threading.Lock()


def _get_supabase_auth_providers(force_refresh: bool = False) -> dict:
    """Query Supabase GoTrue /auth/v1/settings cleanly with a 5-minute TTL cache."""
    now = time.time()
    with _AUTH_PROVIDERS_LOCK:
        cached = _AUTH_PROVIDERS_CACHE.get("data")
        if not force_refresh and cached is not None and (now - float(_AUTH_PROVIDERS_CACHE.get("ts") or 0.0) < 300.0):
            return dict(cached)

    info = {"google": False, "email": True, "autoconfirm": True}
    if not (SUPABASE_URL and SUPABASE_KEY):
        return info
    try:
        res = requests.get(
            supabase_auth_url("settings"),
            headers={"apikey": SUPABASE_KEY},
            timeout=6,
        )
        if res.status_code == 200:
            payload = res.json() or {}
            ext = payload.get("external") or {}
            info = {
                "google": bool(ext.get("google")),
                "email": bool(ext.get("email", True)),
                "autoconfirm": bool(payload.get("mailer_autoconfirm", True)),
            }
            with _AUTH_PROVIDERS_LOCK:
                _AUTH_PROVIDERS_CACHE["ts"] = time.time()
                _AUTH_PROVIDERS_CACHE["data"] = dict(info)
    except Exception as exc:
        logger.warning(f"Could not read Supabase auth settings: {exc}")
    return info


def _try_password_login_payload(email: str, password: str) -> Optional[dict]:
    """Exchange email + password for a live Supabase session if credentials match."""
    if not (SUPABASE_URL and SUPABASE_KEY):
        return None
    try:
        res = requests.post(
            supabase_auth_url("token?grant_type=password"),
            headers={"apikey": SUPABASE_KEY, "Content-Type": "application/json"},
            json={"email": email, "password": password},
            timeout=20,
        )
        if res.status_code < 400:
            compact = compact_auth_response(res.json())
            if compact.get("access_token"):
                return compact
    except Exception as exc:
        logger.warning(f"Password login exchange note: {exc}")
    return None


@app.get("/api/auth/providers")
def auth_providers():
    return _get_supabase_auth_providers()


@app.post("/api/auth/signup")
def auth_signup(body: AuthRequest, request: Request):
    """Register a user via Supabase and return a live session immediately without forcing a second login."""
    enforce_rate_limit(request, "auth_signup", max_requests=8, window_seconds=600)
    email, password = validate_signup_credentials(body.email, body.password)
    ip = _client_ip(request)

    def _auto_login_existing_or_409() -> dict:
        _check_login_lockout(ip, email)
        logged_in = _try_password_login_payload(email, password)
        if logged_in:
            _clear_login_failures(ip, email)
            logged_in["message"] = "Welcome back! Signed in."
            return logged_in
        _record_login_failure(ip, email)
        raise HTTPException(
            409,
            "An account with this email already exists. Enter your existing password to sign in.",
        )

    # Prefer zero-email instant confirmed signup when SUPABASE_SERVICE_ROLE_KEY is provisioned
    service_key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    if service_key and SUPABASE_URL:
        try:
            admin_res = requests.post(
                supabase_auth_url("admin/users"),
                headers={
                    "apikey": service_key,
                    "Authorization": f"Bearer {service_key}",
                    "Content-Type": "application/json",
                },
                json={"email": email, "password": password, "email_confirm": True},
                timeout=20,
            )
            if admin_res.status_code < 400:
                logged_in = _try_password_login_payload(email, password)
                if logged_in:
                    return logged_in
            else:
                err_txt = admin_res.text.lower()
                if "already" in err_txt or "exists" in err_txt:
                    return _auto_login_existing_or_409()
        except HTTPException:
            raise
        except Exception as admin_exc:
            logger.warning(f"Admin instant signup fallback note: {admin_exc}")

    res = requests.post(
        supabase_auth_url("signup"),
        headers={"apikey": SUPABASE_KEY, "Content-Type": "application/json"},
        json={"email": email, "password": password},
        timeout=30,
    )
    if res.status_code >= 400:
        logger.warning(f"Supabase signup error ({res.status_code}): {res.text[:300]}")
        try:
            err_data = res.json()
            raw_msg = str(err_data.get("msg") or err_data.get("error_description") or err_data.get("message") or "").lower()
            err_code = str(err_data.get("error_code") or "").lower()
        except Exception:
            raw_msg = ""
            err_code = ""
        if "already registered" in raw_msg or "already exists" in raw_msg or "user_already_exists" in err_code:
            return _auto_login_existing_or_409()
        if res.status_code == 429 or "rate limit" in raw_msg or "over_email_send_rate_limit" in err_code:
            raise HTTPException(
                429,
                "Signup email limit reached on Supabase. Disable 'Confirm email' in Supabase -> Authentication -> Providers -> Email for instant signups.",
            )
        if "sending confirmation" in raw_msg or "smtp" in raw_msg or "mail" in raw_msg:
            raise HTTPException(
                503,
                "Confirmation email could not be sent. Disable 'Confirm email' in Supabase -> Authentication -> Providers -> Email for instant signup.",
            )
        if "email_address_invalid" in err_code or ("invalid" in raw_msg and "email" in raw_msg):
            raise HTTPException(400, "Please use a valid email address (e.g. Gmail, Outlook, or your domain).")
        if "password" in raw_msg:
            raise HTTPException(400, "Password did not meet security requirements. Use 8+ chars with letters and numbers.")
        raise HTTPException(400, "Could not create account right now. Please check your email and password (8+ chars, letters + numbers).")
    compact = compact_auth_response(res.json())
    if not compact.get("access_token"):
        logged_in = _try_password_login_payload(email, password)
        if logged_in:
            return logged_in
    return compact

@app.post("/api/auth/login")
def auth_login(body: AuthRequest, request: Request):
    enforce_rate_limit(request, "auth_login", max_requests=15, window_seconds=60)
    email = (body.email or "").strip().lower()
    if not email or not body.password or len(body.password) > 128:
        raise HTTPException(400, "Email and password are required.")
    ip = _client_ip(request)
    _check_login_lockout(ip, email)
    res = requests.post(
        supabase_auth_url("token?grant_type=password"),
        headers={"apikey": SUPABASE_KEY, "Content-Type": "application/json"},
        json={"email": email, "password": body.password},
        timeout=30,
    )
    if res.status_code >= 400:
        _record_login_failure(ip, email)
        try:
            err_msg = str(res.json().get("error_description") or res.json().get("msg") or "").lower()
        except Exception:
            err_msg = ""
        if "not confirmed" in err_msg:
            raise HTTPException(403, "Please confirm your email address, or ask the site admin to enable instant signup.")
        # Generic error prevents account enumeration
        raise HTTPException(401, "Invalid email or password.")
    _clear_login_failures(ip, email)
    return compact_auth_response(res.json())

@app.post("/api/auth/refresh")
def auth_refresh(body: RefreshRequest, request: Request):
    enforce_rate_limit(request, "auth_refresh", max_requests=20, window_seconds=60)
    token = (body.refresh_token or "").strip()
    if not token:
        raise HTTPException(400, "Refresh token is required.")
    try:
        res = requests.post(
            supabase_auth_url("token?grant_type=refresh_token"),
            headers={"apikey": SUPABASE_KEY, "Content-Type": "application/json"},
            json={"refresh_token": token},
            timeout=20,
        )
    except requests.RequestException as exc:
        raise HTTPException(503, "Could not reach auth service.") from exc
    if res.status_code >= 400:
        raise HTTPException(401, "Session refresh failed. Please sign in again.")
    return compact_auth_response(res.json())

@app.get("/api/auth/session")
def auth_session(request: Request):
    token = get_bearer_token(request)
    if not token:
        raise HTTPException(401, "Login token is required.")
    user = read_auth_user(token)
    return {
        "user_id": user.get("id"),
        "email": user.get("email"),
        "access_token": token,
        "message": "Authenticated.",
    }

@app.get("/api/auth/google")
async def auth_google(redirect_to: str = ""):
    from urllib.parse import quote
    safe_redirect = validate_oauth_redirect(redirect_to)
    providers = await run_in_threadpool(_get_supabase_auth_providers)
    if not providers.get("google"):
        sep = "&" if "?" in safe_redirect else "?"
        return RedirectResponse(f"{safe_redirect}{sep}auth_error=google_not_enabled")
    url = f"{supabase_auth_url('authorize')}?provider=google&redirect_to={quote(safe_redirect, safe='')}"
    return RedirectResponse(url)


DEFAULT_YOUTUBE_COOKIES = """# Netscape HTTP Cookie File
# This file is generated by yt-dlp. Do not edit.

.youtube.com\tTRUE\t/\tFALSE\t0\tPREF\tf6=40000000&hl=en&tz=UTC
.youtube.com\tTRUE\t/\tTRUE\t0\tSOCS\tCAI
"""


def _cookiefile_path():
    """
    Resolve a user-configured cookies.txt for yt-dlp when provided via env vars.
    Avoids injecting placeholder cookies that can trigger stricter YouTube checks.
    """
    path_env = (os.getenv("YTDLP_COOKIES_FILE") or "").strip()
    if path_env and path_env.lower() != "dummy" and os.path.exists(path_env):
        return path_env

    content_env = (os.getenv("YTDLP_COOKIES_CONTENT") or "").strip()
    if content_env and content_env.lower() != "dummy" and len(content_env) > 20:
        # Support Base64-encoded cookies.txt (preserves newlines when pasted into single-line secret inputs)
        if "\n" not in content_env and not content_env.startswith("#"):
            try:
                import base64
                decoded = base64.b64decode(content_env).decode("utf-8", errors="ignore")
                if "\t" in decoded and ("\n" in decoded or "youtube.com" in decoded):
                    content_env = decoded
            except Exception:
                pass
        tmp_dir = tempfile.gettempdir() if hasattr(tempfile, "gettempdir") else "/tmp"
        tmp_path = os.path.join(tmp_dir, "yt_cookies.txt")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(content_env)
            return tmp_path
        except Exception as e:
            logger.warning(f"Could not materialize YTDLP_COOKIES_CONTENT: {e}")
    return None


def _find_downloaded_media_file(base_path: str, min_bytes: int = 50_000) -> Optional[str]:
    stem = os.path.splitext(base_path)[0]
    candidates = [
        base_path,
        base_path + ".mp4",
        base_path + ".mkv",
        base_path + ".webm",
        stem + ".mp4",
        stem + ".mkv",
        stem + ".webm",
        stem + ".m4a",
        stem + ".mp3",
    ]
    for path in candidates:
        if os.path.exists(path) and os.path.getsize(path) >= min_bytes:
            return path
    parent = os.path.dirname(base_path) or "."
    prefix = os.path.basename(stem)
    if os.path.isdir(parent):
        for fname in os.listdir(parent):
            if fname.startswith(prefix) and not fname.endswith((".part", ".ytdl")):
                full = os.path.join(parent, fname)
                if os.path.isfile(full) and os.path.getsize(full) >= min_bytes:
                    return full
    return None


def _pot_server_alive(wait_sec: float = 0.0) -> bool:
    import socket
    deadline = time.time() + max(0.0, wait_sec)
    while True:
        try:
            with socket.create_connection(("127.0.0.1", 4416), timeout=0.2):
                return True
        except OSError:
            if time.time() >= deadline:
                return False
            time.sleep(0.15)


def _yt_dlp_base_opts(is_youtube: bool = False, use_cookies: bool = True, impersonate: bool = False) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "retries": 2,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 16,
        "socket_timeout": 15,
        "continuedl": True,
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        },
    }
    if impersonate and _has_curl_cffi():
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            opts["impersonate"] = ImpersonateTarget.from_str("chrome")
        except Exception:
            pass
    if is_youtube:
        cookiefile = _cookiefile_path() if use_cookies else None
        yt_args: Dict[str, Any] = {}
        extractor_args: Dict[str, Any] = {}
        if cookiefile:
            opts["cookiefile"] = cookiefile
        else:
            yt_args["player_client"] = ["mweb", "web", "android_vr", "tv_embedded", "ios"]
        po_token = (os.getenv("YTDLP_PO_TOKEN") or "").strip()
        if po_token and po_token.lower() != "dummy":
            yt_args["po_token"] = [po_token]
        if yt_args:
            extractor_args["youtube"] = yt_args
        if _pot_server_alive(wait_sec=1.2 if os.path.exists("/opt/bgutil-ytdlp-pot-provider/server/src/main.ts") else 0.0):
            extractor_args["youtubepot-bgutilhttp"] = {"base_url": ["http://127.0.0.1:4416"]}
        if extractor_args:
            opts["extractor_args"] = extractor_args
        if os.path.exists("/usr/local/bin/deno"):
            opts["js_runtimes"] = {"deno": {"path": "/usr/local/bin/deno"}}
        opts["remote_components"] = ["ejs:github"]
    # Paid residential proxies bill per GB, so only YouTube (which blocks datacenter IPs) uses it.
    proxy = (os.getenv("YTDLP_PROXY") or "").strip()
    if is_youtube and proxy and proxy.lower() != "dummy":
        opts["proxy"] = proxy
    return opts


def _has_curl_cffi() -> bool:
    try:
        import curl_cffi  # noqa: F401
        return True
    except Exception:
        return False


def _friendly_platform_error(raw_msg: str, is_youtube: bool = False) -> str:
    msg = str(raw_msg or "").strip()
    low = msg.lower()
    if "not currently live" in low or "is offline" in low:
        return "This channel is currently offline. Paste a live stream URL while broadcasting, a clip link, or a VOD replay."
    if "comfortable for some audiences" in low or "log in for access" in low:
        return "This TikTok post is age/audience-restricted and requires login — only public unrestricted posts can be fetched anonymously."
    if "drm" in low:
        return "This video is DRM-protected and cannot be downloaded or clipped."
    if is_youtube and ("sign in to confirm" in low or "not a bot" in low or "403" in low):
        return "YouTube blocked this server request. Open Clipz on Android for free on-device YouTube import, or upload the video file directly."
    return msg


def is_tiktok_url(url: str) -> bool:
    """Return True only when url targets a legitimate TikTok host."""
    try:
        host = (urlsplit(str(url or "").strip()).hostname or "").strip().lower().rstrip(".")
    except Exception:
        return False
    return host == "tiktok.com" or host.endswith(".tiktok.com")


def _norm_public_https_url(raw_url: str, base_origin: str = "") -> str:
    """Normalize and SSRF-validate a public HTTPS media or cover URL."""
    val = str(raw_url or "").strip()
    if not val:
        return ""
    if val.startswith("/") and base_origin:
        val = base_origin.rstrip("/") + val
    if not val.startswith("https://"):
        return ""
    try:
        return validate_public_http_url(val, allow_dns_failure=False)
    except Exception:
        return ""


MAX_TIKTOK_FALLBACK_BYTES = 512 * 1024 * 1024


def _resolve_tiktok_public_api(url: str, include_hd: bool = False) -> Optional[dict]:
    """
    Resolve public TikTok video metadata & direct CDN MP4 URLs when yt-dlp web
    scraping receives datacenter geo/classification blocks (e.g. status 10231)
    on genuinely public, shareable posts. Private/removed posts still fail cleanly.
    """
    if not is_tiktok_url(url):
        return None
    try:
        safe_url = validate_public_http_url(url, allow_dns_failure=False)
        req_params = {"url": safe_url}
        if include_hd:
            req_params["hd"] = "1"
        with socket_guard_scope(enabled=True):
            resp = requests.get(
                "https://www.tikwm.com/api/",
                params=req_params,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Accept": "application/json",
                },
                timeout=18,
                allow_redirects=False,
            )
        if resp.status_code != 200:
            return None
        payload = resp.json() if resp.content else {}
    except Exception as exc:
        logger.warning("TikTok public API fallback failed: %s", exc)
        return None

    if not isinstance(payload, dict) or payload.get("code") != 0:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    base_origin = "https://www.tikwm.com"
    hdplay_url = _norm_public_https_url(data.get("hdplay"), base_origin)
    play_url = _norm_public_https_url(data.get("play"), base_origin)
    wmplay_url = _norm_public_https_url(data.get("wmplay"), base_origin)
    music_url = _norm_public_https_url(data.get("music"), base_origin)
    cover_url = _norm_public_https_url(data.get("origin_cover") or data.get("cover"), base_origin)

    if not (hdplay_url or play_url or wmplay_url):
        return None

    hd_bytes = int(data.get("hd_size") or data.get("size") or 0) or None
    sd_bytes = int(data.get("size") or data.get("wm_size") or 0) or None
    formats = []
    if hdplay_url:
        formats.append({
            "format_id": "hdplay",
            "url": hdplay_url,
            "ext": "mp4",
            "height": 1080,
            "vcodec": "h264",
            "acodec": "aac",
            "filesize": hd_bytes,
        })
    if play_url:
        formats.append({
            "format_id": "play",
            "url": play_url,
            "ext": "mp4",
            "height": 720 if hdplay_url else 1080,
            "vcodec": "h264",
            "acodec": "aac",
            "filesize": sd_bytes,
        })
    if not formats and wmplay_url:
        formats.append({
            "format_id": "wmplay",
            "url": wmplay_url,
            "ext": "mp4",
            "height": 720,
            "vcodec": "h264",
            "acodec": "aac",
            "filesize": int(data.get("wm_size") or 0) or None,
        })
    formats.append({
        "format_id": "audio",
        "url": music_url or play_url or hdplay_url or wmplay_url,
        "ext": "mp3",
        "vcodec": "none",
        "acodec": "mp3",
        "filesize": None,
    })

    author = data.get("author") if isinstance(data.get("author"), dict) else {}
    uploader = str(author.get("unique_id") or author.get("nickname") or "TikTok").strip()
    raw_title = str(data.get("title") or "").strip()
    return {
        "id": str(data.get("id") or ""),
        "title": raw_title or f"TikTok by @{uploader}",
        "description": raw_title,
        "uploader": uploader,
        "duration": int(float(data.get("duration") or 0)),
        "thumbnail": cover_url,
        "webpage_url": safe_url,
        "extractor": "tiktok:public",
        "extractor_key": "TikTok",
        "is_live": False,
        "formats": formats,
        "_clipz_tiktok_streams": {
            "hdplay": hdplay_url,
            "play": play_url,
            "wmplay": wmplay_url,
            "music": music_url,
        },
    }


def _download_tiktok_public_media(
    info: dict,
    dest_path: str,
    *,
    quality: str = "best_mp4",
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
) -> str:
    """Download resolved TikTok public MP4 URL under strict SSRF guards and optionally transcode/trim."""
    streams = info.get("_clipz_tiktok_streams") if isinstance(info, dict) else None
    if not isinstance(streams, dict):
        raise RuntimeError("Missing TikTok stream metadata.")

    if quality in ("720p_mp4", "480p_mp4"):
        stream_url = streams.get("play") or streams.get("hdplay") or streams.get("wmplay") or ""
    else:
        stream_url = streams.get("hdplay") or streams.get("play") or streams.get("wmplay") or ""
    safe_stream = _norm_public_https_url(stream_url)
    if not safe_stream:
        raise RuntimeError("TikTok fallback did not return a valid public HTTPS video stream.")

    is_audio = quality == "audio_mp3"
    wants_trim = start_sec is not None and end_sec is not None and float(end_sec) > float(start_sec) + 1.0
    needs_ffmpeg = is_audio or wants_trim
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    raw_mp4 = f"{dest_path}.raw.mp4" if needs_ffmpeg else dest_path

    try:
        total = 0
        with socket_guard_scope(enabled=True):
            with requests.get(
                safe_stream,
                stream=True,
                timeout=60,
                allow_redirects=True,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Referer": "https://www.tiktok.com/",
                },
            ) as resp:
                resp.raise_for_status()
                validate_public_http_url(resp.url, allow_dns_failure=False)
                with open(raw_mp4, "wb") as out_f:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_TIKTOK_FALLBACK_BYTES:
                            raise RuntimeError("TikTok video exceeds maximum 512 MB download cap.")
                        out_f.write(chunk)
        if total < 5_000:
            raise RuntimeError("TikTok stream returned an empty or unreadable file.")

        if needs_ffmpeg:
            ffmpeg_bin = resolve_media_binary("FFMPEG_BINARY", "ffmpeg")
            cmd = [ffmpeg_bin, "-y"]
            if wants_trim:
                cmd.extend(["-ss", f"{max(0.0, float(start_sec)):.3f}", "-to", f"{float(end_sec):.3f}"])
            cmd.extend(["-i", raw_mp4])
            if is_audio:
                cmd.extend(["-vn", "-acodec", "libmp3lame", "-b:a", "192k", dest_path])
            else:
                cmd.extend(["-c", "copy", "-movflags", "+faststart", dest_path])
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=120)

        if not os.path.exists(dest_path) or os.path.getsize(dest_path) < 5_000:
            raise RuntimeError("TikTok media conversion failed to produce an output file.")
        return dest_path
    finally:
        if needs_ffmpeg and os.path.exists(raw_mp4):
            try:
                os.remove(raw_mp4)
            except OSError:
                pass


def _inspect_tiktok_parallel(url: str) -> Optional[dict]:
    """
    Race Chrome-impersonated yt-dlp against the fast public TikTok API concurrently.
    Returns yt-dlp immediately when healthy (~1.8s), or the concurrent public API
    (~2.0-4.2s) if TikTok withholds SSR streams (10231 / audience gate), avoiding
    any sequential wait penalty.
    """
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="tt_inspect")
    yt_fut = pool.submit(
        lambda: _run_yt_dlp_with_fallback(
            {"skip_download": True, "writesubtitles": False, "writeautomaticsub": False, "ignore_no_formats_error": True},
            False,
            lambda ydl: ydl.extract_info(url, download=False),
            source_url=url,
        )
    )
    api_fut = pool.submit(lambda: _resolve_tiktok_public_api(url, include_hd=False))

    def _valid_yt(raw: Any) -> Optional[dict]:
        if not isinstance(raw, dict):
            return None
        entry = raw
        if "entries" in entry and entry["entries"]:
            entry = next((e for e in entry["entries"] if e), entry)
        has_media = bool(entry.get("formats")) or bool(entry.get("is_live") or entry.get("live_status") == "is_live")
        return entry if has_media else None

    try:
        done, pending = concurrent.futures.wait(
            [yt_fut, api_fut], timeout=25.0, return_when=concurrent.futures.FIRST_COMPLETED
        )
        yt_err: Optional[Exception] = None

        if yt_fut in done:
            try:
                res = _valid_yt(yt_fut.result())
                if res:
                    return res
            except Exception as exc:
                yt_err = exc

        if api_fut in done:
            try:
                api_res = api_fut.result()
            except Exception:
                api_res = None
            if api_res:
                if yt_fut in pending:
                    w_grace, _ = concurrent.futures.wait([yt_fut], timeout=0.35)
                    if yt_fut in w_grace:
                        try:
                            res = _valid_yt(yt_fut.result())
                            if res:
                                return res
                        except Exception as exc:
                            yt_err = exc
                return api_res

        for rem in list(pending):
            w_rem, _ = concurrent.futures.wait([rem], timeout=20.0)
            if rem not in w_rem:
                continue
            try:
                val = rem.result()
                if rem is yt_fut:
                    res = _valid_yt(val)
                    if res:
                        return res
                elif val:
                    return val
            except Exception as exc:
                if rem is yt_fut:
                    yt_err = exc

        if yt_err is not None:
            raise yt_err
        return None
    finally:
        for fut in (yt_fut, api_fut):
            fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        pool.shutdown(wait=False, cancel_futures=True)


def _download_via_cached_info_or_extract(ydl, cached_info: Optional[dict], url: str):
    """Download directly from cached inspect formats (skipping duplicate webpage scrape), falling back to extract_info on stale URLs."""
    if isinstance(cached_info, dict) and cached_info.get("formats") and not cached_info.get("_clipz_tiktok_streams"):
        pre_info = copy.deepcopy(cached_info)
        for stale_key in ("requested_formats", "requested_downloads", "requested_subtitles", "format", "format_id", "ext"):
            pre_info.pop(stale_key, None)
        try:
            return ydl.process_ie_result(pre_info, download=True)
        except Exception as reuse_exc:
            logger.warning("Cached inspect download fell back to fresh extraction: %s", str(reuse_exc)[:120])
    return ydl.extract_info(url, download=True)


def _run_yt_dlp_with_fallback(extra_opts: dict, is_youtube: bool, runner, source_url: str = ""):
    """Run yt-dlp inside thread-scoped SSRF guard with PO-Token priority & cookie/TikTok API retries."""
    proxy = (os.getenv("YTDLP_PROXY") or "").strip()
    guard_enabled = not (is_youtube and proxy and proxy.lower() != "dummy")
    pot_ready = is_youtube and _pot_server_alive()
    first_use_cookies = not pot_ready
    is_tiktok = is_tiktok_url(source_url)
    primary_impersonate = is_tiktok and _has_curl_cffi()
    primary_opts = {
        **_yt_dlp_base_opts(is_youtube=is_youtube, use_cookies=first_use_cookies, impersonate=primary_impersonate),
        **extra_opts,
    }
    with socket_guard_scope(enabled=guard_enabled):
        try:
            with yt_dlp.YoutubeDL(primary_opts) as ydl:
                return runner(ydl)
        except Exception as primary_err:
            if is_youtube:
                fallback_use_cookies = not first_use_cookies
                if fallback_use_cookies and not _cookiefile_path():
                    raise
                logger.warning(
                    "YouTube yt-dlp call failed (use_cookies=%s, pot=%s: %s); retrying with use_cookies=%s...",
                    first_use_cookies,
                    pot_ready,
                    str(primary_err)[:160],
                    fallback_use_cookies,
                )
                fallback_opts = {**_yt_dlp_base_opts(is_youtube=True, use_cookies=fallback_use_cookies), **extra_opts}
                with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                    return runner(ydl)
            if is_tiktok:
                err_low = str(primary_err).lower()
                # When Chrome TLS impersonation already ran and TikTok still withheld SSR HTML (10231 / classified),
                # skip repeating the same webpage scrape and hand off immediately to the public API resolver.
                if primary_impersonate and (
                    "10231" in err_low
                    or "comfortable for some audiences" in err_low
                    or "log in for access" in err_low
                ):
                    raise
                logger.warning("TikTok primary yt-dlp failed (%s); retrying with Chrome impersonate + alt API host...", str(primary_err)[:140])
                tt_opts = {**_yt_dlp_base_opts(is_youtube=False, use_cookies=False, impersonate=True), **extra_opts}
                existing_ea = dict(tt_opts.get("extractor_args") or {})
                existing_ea["tiktok"] = {"api_hostname": ["api22-normal-c-useast1a.tiktokv.com", "api16-normal-c-useast1a.tiktokv.com"]}
                tt_opts["extractor_args"] = existing_ea
                with yt_dlp.YoutubeDL(tt_opts) as ydl:
                    return runner(ydl)
            raise


def _pick_live_stream_target(info: dict, max_height: int = 1080) -> Tuple[str, Dict[str, str]]:
    """Select the cleanest HLS/stream URL + HTTP headers for bounded FFmpeg live capture."""
    formats = info.get("formats") or []
    best_fmt = None
    best_score = (-1, -1)
    for fmt in formats:
        u = fmt.get("url")
        if not u:
            continue
        vcodec = fmt.get("vcodec") or ""
        if vcodec == "none":
            continue
        h = int(fmt.get("height") or 0)
        in_cap = 1 if (h <= max_height or h == 0) else 0
        proto = str(fmt.get("protocol") or "").lower()
        is_hls = 1 if "m3u8" in proto else 0
        score_tuple = (in_cap, (h if in_cap else -h) + is_hls * 10)
        if score_tuple > best_score:
            best_score = score_tuple
            best_fmt = fmt
    stream_url = (best_fmt or {}).get("url") or info.get("url") or ""
    if not stream_url:
        raise RuntimeError("No playable live stream URL was returned by the platform.")
    headers = dict((best_fmt or {}).get("http_headers") or info.get("http_headers") or {})
    return stream_url, headers


def _capture_bounded_live_stream(
    info: dict,
    out_file: str,
    duration_sec: int = 120,
    audio_only: bool = False,
    max_height: int = 1080,
    job_id: Optional[str] = None,
) -> str:
    """Capture a bounded N-second window from an active live HLS stream without hanging until timeout."""
    bounded_sec = max(20, min(int(duration_sec or 120), 600))
    stream_url, headers = _pick_live_stream_target(info, max_height=max_height)
    validate_public_http_url(stream_url, allow_dns_failure=False)

    ffmpeg_bin = resolve_media_binary("FFMPEG_BINARY", "ffmpeg")
    if job_id:
        push_job_update(job_id, progress=12, current_step=f"Capturing {bounded_sec}s live stream window...")

    header_lines = []
    ua = headers.get("User-Agent") or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    for hk, hv in headers.items():
        if hk.lower() != "user-agent" and hv:
            clean_v = str(hv).replace("\r", "").replace("\n", "")
            header_lines.append(f"{hk}: {clean_v}")

    base_cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-user_agent", ua]
    if header_lines:
        base_cmd += ["-headers", "\r\n".join(header_lines) + "\r\n"]
    base_cmd += ["-rw_timeout", "15000000", "-i", stream_url, "-t", str(bounded_sec)]

    if audio_only:
        cmd = base_cmd + ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "128k", out_file]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=bounded_sec + 90)
        if proc.returncode != 0 or not os.path.exists(out_file) or os.path.getsize(out_file) < 10_000:
            raise RuntimeError(f"Live audio capture failed: {(proc.stderr or '')[-300:]}")
        return out_file

    # Fast lossless copy first; fall back to clean H.264/AAC transcode if stream parameters prevent direct remux.
    copy_cmd = base_cmd + ["-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out_file]
    proc = subprocess.run(copy_cmd, capture_output=True, text=True, timeout=bounded_sec + 90)
    if proc.returncode != 0 or not os.path.exists(out_file) or os.path.getsize(out_file) < 20_000:
        encode_cmd = base_cmd + [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", out_file,
        ]
        proc2 = subprocess.run(encode_cmd, capture_output=True, text=True, timeout=bounded_sec + 180)
        if proc2.returncode != 0 or not os.path.exists(out_file) or os.path.getsize(out_file) < 20_000:
            raise RuntimeError(f"Live stream capture failed: {(proc2.stderr or proc.stderr or '')[-300:]}")

    if job_id:
        push_job_update(job_id, progress=20, current_step=f"Captured {bounded_sec}s live stream cleanly.")
    return out_file


try:
    from backend.youtube_fallback import active_fallback_provider, download_via_fallback
except ImportError:
    from youtube_fallback import active_fallback_provider, download_via_fallback


def download_video_ingest(
    url: str,
    out_dir: str,
    job_id: str = None,
    live_duration_sec: int = 120,
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
) -> str:
    """Download a source video (VOD, clip, or bounded live window) across YouTube, TikTok, Instagram, Twitch, Kick, and web links."""
    if is_youtube_url(url):
        url = normalize_youtube_url(url)

    os.makedirs(out_dir, exist_ok=True)
    out_file = os.path.join(out_dir, f"video_{uuid.uuid4().hex[:8]}.mp4")
    is_youtube = is_youtube_url(url)
    if job_id:
        push_job_update(job_id, progress=8, current_step="Importing video from YouTube..." if is_youtube else "Checking video source & stream status...")

    try:
        is_tt = is_tiktok_url(url)
        cached = _get_cached_inspect(url)
        info = cached[1] if cached else None
        if info is None:
            # Preflight info check detects active Twitch/Kick livestreams & DRM before starting an unbounded transfer.
            info = _inspect_tiktok_parallel(url) if is_tt else _run_yt_dlp_with_fallback(
                {"skip_download": True},
                is_youtube,
                lambda ydl: ydl.extract_info(url, download=False),
                source_url=url,
            )
        if info and "entries" in info and info["entries"]:
            info = next((e for e in info["entries"] if e), info)
        if info and info.get("has_drm"):
            raise RuntimeError("This video is DRM-protected and cannot be downloaded or clipped.")

        if isinstance(info, dict) and info.get("_clipz_tiktok_streams"):
            _download_tiktok_public_media(
                info,
                out_file,
                quality="best_mp4",
                start_sec=start_sec,
                end_sec=end_sec,
            )
            if job_id:
                push_job_update(job_id, progress=20, current_step="Video import completed successfully.")
            return out_file

        is_live = bool(info and (info.get("is_live") or info.get("live_status") == "is_live"))
        if is_live:
            return _capture_bounded_live_stream(
                info,
                out_file,
                duration_sec=live_duration_sec,
                audio_only=False,
                max_height=1080,
                job_id=job_id,
            )

        extra_opts: Dict[str, Any] = {
            "format": (
                "best[height=1080][ext=mp4][vcodec!=none][acodec!=none]/"
                "best[height<=1080][height>=1080][ext=mp4]/"
                "bestvideo[height=1080][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                "bestvideo[height=1080]+bestaudio/"
                "best[height<=1080][height>=720][ext=mp4][vcodec!=none][acodec!=none]/"
                "bestvideo[height<=1080][height>=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                "bestvideo[height<=1080][height>=720]+bestaudio/"
                "best[height<=1080]/bestvideo+bestaudio/best"
            ),
            "merge_output_format": "mp4",
            "outtmpl": out_file,
        }
        if start_sec is not None and end_sec is not None and float(end_sec) > float(start_sec) + 2.0:
            extra_opts["download_ranges"] = download_range_func(None, [(max(0.0, float(start_sec)), float(end_sec))])
            extra_opts["force_keyframes_at_cuts"] = False
            if job_id:
                push_job_update(job_id, progress=12, current_step="Downloading selected broadcast window...")

        logger.info("Starting yt-dlp ingestion for %s", "YouTube" if is_youtube else "non-YouTube source")
        _run_yt_dlp_with_fallback(
            extra_opts,
            is_youtube,
            lambda ydl: _download_via_cached_info_or_extract(ydl, info, url),
            source_url=url,
        )
        downloaded = _find_downloaded_media_file(out_file, min_bytes=50_000)
        if not downloaded:
            raise RuntimeError("The downloader finished without producing a valid video file.")
        if downloaded != out_file:
            os.replace(downloaded, out_file)
        if job_id:
            push_job_update(job_id, progress=20, current_step="Video import completed successfully.")
        return out_file
    except Exception as exc:
        logger.exception("yt-dlp ingestion failed")
        if is_youtube:
            fb_path = download_via_fallback(url, out_dir, video_id=extract_youtube_id(url), audio_only=False)
            if fb_path:
                if job_id:
                    push_job_update(job_id, progress=20, current_step="Video imported via fallback provider.")
                return fb_path
        elif is_tiktok_url(url):
            tt_info = _resolve_tiktok_public_api(url)
            if tt_info:
                _download_tiktok_public_media(
                    tt_info,
                    out_file,
                    quality="best_mp4",
                    start_sec=start_sec,
                    end_sec=end_sec,
                )
                if job_id:
                    push_job_update(job_id, progress=20, current_step="Video import completed successfully.")
                return out_file
        friendly = _friendly_platform_error(str(exc), is_youtube=is_youtube)
        if is_youtube and friendly != str(exc):
            raise IngestionBlockedError(friendly) from exc
        if friendly != str(exc):
            raise RuntimeError(friendly) from exc
        raise RuntimeError(f"Could not import this video: {friendly}. Try another source or upload the video file.") from exc

YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com"}
YOUTUBE_VIDEO_ID_RE = re.compile(r"^[0-9A-Za-z_-]{11}$")


def extract_youtube_id(url: str) -> Optional[str]:
    """Extract a YouTube video ID from watch, short, embed, live and nocookie URLs."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        value = url.strip()
        parsed = urlsplit(value if "://" in value else f"https://{value}")
        host = (parsed.hostname or "").lower().rstrip(".")
        if host not in YOUTUBE_HOSTS:
            return None
        query_id = parse_qs(parsed.query).get("v", [None])[0]
        if query_id and YOUTUBE_VIDEO_ID_RE.fullmatch(query_id):
            return query_id
        segments = [part for part in parsed.path.split("/") if part]
        if host in {"youtu.be", "www.youtu.be"}:
            video_id = segments[0] if segments else None
        elif len(segments) >= 2 and segments[0].lower() in {"live", "shorts", "embed", "v"}:
            video_id = segments[1]
        else:
            video_id = None
        return video_id if video_id and YOUTUBE_VIDEO_ID_RE.fullmatch(video_id) else None
    except (TypeError, ValueError):
        return None


def is_youtube_url(url: str) -> bool:
    return extract_youtube_id(url) is not None


def normalize_youtube_url(url: str) -> str:
    """Canonicalize supported YouTube URL variants before sending them to yt-dlp."""
    video_id = extract_youtube_id(url)
    if not video_id:
        raise ValueError("Unsupported or invalid YouTube URL.")
    return f"https://www.youtube.com/watch?v={video_id}"


def fetch_youtube_transcript_words(url_or_id: str) -> List[dict]:
    """Fetch YouTube captions as approximate word timestamps without downloading media."""
    video_id = url_or_id if re.fullmatch(r"[0-9A-Za-z_-]{11}", url_or_id) else extract_youtube_id(url_or_id)
    if not video_id:
        return []

    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        api = YouTubeTranscriptApi()
        transcript = api.fetch(video_id)
        words: List[dict] = []

        raw_items = []
        for item in transcript:
            if isinstance(item, dict):
                start = float(item.get("start", 0.0) or 0.0)
                duration = float(item.get("duration", 2.0) or 2.0)
                text = str(item.get("text", "") or "")
            else:
                start = float(getattr(item, "start", 0.0) or 0.0)
                duration = float(getattr(item, "duration", 2.0) or 2.0)
                text = str(getattr(item, "text", "") or "")
            clean_text = text.replace("\n", " ").strip()
            if clean_text:
                raw_items.append({"start": start, "duration": duration, "text": clean_text})

        # Remove YouTube's rolling-window duplicate words between consecutive caption lines
        words: List[dict] = []
        for item in raw_items:
            parts = [p for p in re.split(r"\s+", item["text"]) if p]
            if not parts:
                continue

            # Check overlap between previous words and current line start
            max_check = min(len(parts), len(words), 12)
            best_overlap = 0
            for k in range(max_check, 0, -1):
                prev_sub = [w["word"].lower().strip(".,!?\"'") for w in words[-k:]]
                curr_sub = [p.lower().strip(".,!?\"'") for p in parts[:k]]
                if prev_sub == curr_sub:
                    best_overlap = k
                    break

            parts_to_add = parts[best_overlap:]
            if not parts_to_add:
                continue

            time_per_word = max(0.08, item["duration"] / max(1, len(parts)))
            item_start_ms = int(item["start"] * 1000)
            for idx, word in enumerate(parts_to_add):
                w_idx = best_overlap + idx
                w_start = int(item_start_ms + w_idx * time_per_word * 1000)
                w_end = int(w_start + time_per_word * 1000)
                # Ensure monotonic timestamp ordering
                if words and w_start < words[-1]["endMs"]:
                    w_start = words[-1]["endMs"]
                    w_end = max(w_start + 100, int(w_start + time_per_word * 1000))
                words.append({"word": word, "startMs": w_start, "endMs": w_end})

        return sanitize_word_timestamps(words)
    except Exception as e:
        logger.warning(f"YouTubeTranscriptApi transcript fetch failed for {video_id}: {e}")

    # Fast cookie-authenticated yt-dlp JSON3 subtitle fallback (fetches full transcript in ~2-3s without downloading video)
    try:
        watch_url = f"https://www.youtube.com/watch?v={video_id}"
        with tempfile.TemporaryDirectory(prefix="clipz-ytsubs-") as sub_dir:
            sub_opts = {
                **_yt_dlp_base_opts(is_youtube=True),
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": ["en", "en-US", "en-GB", "en-orig"],
                "subtitlesformat": "json3",
                "outtmpl": os.path.join(sub_dir, "%(id)s.%(ext)s"),
            }
            with yt_dlp.YoutubeDL(sub_opts) as ydl:
                ydl.download([watch_url])
            json3_files = sorted(
                os.path.join(sub_dir, f) for f in os.listdir(sub_dir) if f.endswith(".json3")
            )
            if json3_files:
                with open(json3_files[0], "r", encoding="utf-8") as sf:
                    payload = json.load(sf)
                yt_words: List[dict] = []
                for ev in payload.get("events") or []:
                    t_start = int(ev.get("tStartMs") or 0)
                    d_dur = int(ev.get("dDurationMs") or 1200)
                    segs = ev.get("segs") or []
                    for seg in segs:
                        seg_text = str(seg.get("utf8") or "").replace("\n", " ").strip()
                        if not seg_text or seg_text == "\n":
                            continue
                        seg_offset = int(seg.get("tOffsetMs") or 0)
                        parts = [p for p in re.split(r"\s+", seg_text) if p]
                        if not parts:
                            continue
                        per_w = max(80, int(max(200, d_dur - seg_offset) / max(1, len(parts))))
                        for idx_p, part in enumerate(parts):
                            ws = t_start + seg_offset + idx_p * per_w
                            we = ws + per_w
                            if yt_words and ws < yt_words[-1]["endMs"]:
                                ws = yt_words[-1]["endMs"]
                                we = max(ws + 90, we)
                            yt_words.append({"word": part, "startMs": ws, "endMs": we})
                cleaned_yt = sanitize_word_timestamps(yt_words)
                if cleaned_yt:
                    logger.info(f"yt-dlp JSON3 subtitle fast-path fetched {len(cleaned_yt)} words for {video_id}.")
                    return cleaned_yt
    except Exception as sub_err:
        logger.warning(f"yt-dlp JSON3 subtitle fallback failed for {video_id}: {sub_err}")

    if monid_api.is_monid_configured():
        try:
            monid_words = monid_api.get_transcript_words(video_id)
            if monid_words:
                logger.info(f"Monid transcript fallback fetched {len(monid_words)} words for {video_id}.")
                return sanitize_word_timestamps(monid_words)
        except Exception as m_err:
            logger.warning(f"Monid transcript fallback note for {video_id}: {m_err}")

    return []


def download_audio_only_ingest(url: str, out_dir: str, job_id: str = None) -> str:
    """Download low-bitrate audio (or smallest stream on HLS VODs) so AI analysis runs before fetching HD scenes."""
    if is_youtube_url(url):
        url = normalize_youtube_url(url)
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.join(out_dir, f"audio_{uuid.uuid4().hex[:8]}")
    if job_id:
        push_job_update(job_id, progress=12, current_step="Downloading audio track for fast transcription...")
    extra_opts = {
        "format": "bestaudio[abr<=128][ext=m4a]/bestaudio[ext=m4a]/bestaudio/worst[height>=240]/best",
        "outtmpl": stem + ".%(ext)s",
    }
    is_yt = is_youtube_url(url)
    try:
        _run_yt_dlp_with_fallback(extra_opts, is_yt, lambda ydl: ydl.download([url]), source_url=url)
    except Exception:
        if is_yt:
            fb_audio = download_via_fallback(url, out_dir, video_id=extract_youtube_id(url), audio_only=True)
            if fb_audio:
                return fb_audio
        raise
    found = _find_downloaded_media_file(stem + ".m4a", min_bytes=5_000)
    if not found:
        raise RuntimeError("Audio-only fast download did not produce a readable audio file.")
    return found


def download_youtube_section(url: str, out_dir: str, start: float, end: float, index: int, job_id: str = None) -> str:
    """Download only the selected YouTube time window to avoid full podcast downloads."""
    url = normalize_youtube_url(url)
    os.makedirs(out_dir, exist_ok=True)
    section_start = max(0.0, start)
    section_end = max(section_start + 3.0, end)
    out_file = os.path.join(out_dir, f"yt_section_{uuid.uuid4().hex[:8]}_{index}.mp4")
    cookiefile = _cookiefile_path()
    po_token = os.getenv("YTDLP_PO_TOKEN")
    proxy = os.getenv("YTDLP_PROXY")
    yt_args = {"player_client": ["android_vr", "android", "mweb"]}
    if po_token:
        yt_args["po_token"] = [po_token]

    def _section_progress_hook(d):
        if d.get("status") == "downloading" and job_id:
            total_b = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded_b = d.get("downloaded_bytes") or 0
            if total_b > 0:
                pct = int((downloaded_b / total_b) * 100)
                push_job_update(
                    job_id,
                    progress=35 + min(20, pct // 5),
                    current_step=f"Downloading selected clip window {index + 1} ({pct}%)..."
                )

    extra_opts = {
        "format": (
            "best[height=1080][ext=mp4][vcodec!=none][acodec!=none]/"
            "bestvideo[height=1080][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[height=1080]+bestaudio/"
            "best[height<=1080][height>=720][ext=mp4][vcodec!=none][acodec!=none]/"
            "bestvideo[height<=1080][height>=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[height<=1080][height>=720]+bestaudio/"
            "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
        ),
        "merge_output_format": "mp4",
        "final_ext": "mp4",
        "outtmpl": out_file,
        "download_ranges": download_range_func(None, [(section_start, section_end)]),
        "force_keyframes_at_cuts": False,
        "progress_hooks": [_section_progress_hook],
    }

    try:
        _run_yt_dlp_with_fallback(extra_opts, True, lambda ydl: ydl.download([url]))
    except Exception as section_err:
        logger.warning(f"download_ranges failed ({section_err}), retrying full stream download fallback...")
        extra_opts.pop("download_ranges", None)
        extra_opts.pop("force_keyframes_at_cuts", None)
        try:
            _run_yt_dlp_with_fallback(extra_opts, True, lambda ydl: ydl.download([url]))
        except Exception as e2:
            logger.warning(f"Full stream retry failed: {e2}")

    found_file = _find_downloaded_media_file(out_file, min_bytes=50_000)
    if found_file and found_file != out_file:
        os.replace(found_file, out_file)

    if not os.path.exists(out_file) or os.path.getsize(out_file) < 50_000:
        fb_video = download_via_fallback(url, out_dir, video_id=extract_youtube_id(url), audio_only=False)
        if fb_video and os.path.exists(fb_video) and os.path.getsize(fb_video) >= 50_000:
            if fb_video != out_file:
                os.replace(fb_video, out_file)
            return out_file

        raise Exception("Failed to fetch video stream. Open Clipz on Android for free YouTube import, or use 'Upload Video File'.")

    return out_file

# ============================================================================
# TIER 2: AI PROCESSING ENGINE (GROQ)
# ============================================================================
class Hook(str, Enum):
    SECRET = "Secret"; REVELATION = "Revelation"; MONEY = "Money"; WARNING = "Warning"
    CURIOSITY = "Curiosity"; STORY = "Story"; TUTORIAL = "Tutorial"; CONTRARIAN = "Contrarian"
    EMOTIONAL = "Emotional"; RETENTION = "Retention"; GENERAL = "General"

@dataclass
class Chunk:
    start: float; end: float; text: str; words: List[dict]; score: int = 0
    hook: str = "General"; reasons: List[str] = field(default_factory=list); viable: bool = False
    broll_query: str = ""
    broll_cues: List[dict] = field(default_factory=list)
    social_caption: str = ""
    hashtags: List[str] = field(default_factory=list)
    @property
    def duration(self): return self.end - self.start
    def title(self) -> str:
        raw = " ".join(w["word"] for w in self.words[:6])
        return re.sub(r"[^\w\s]", "", raw).strip().capitalize()


def sanitize_word_timestamps(words: List[dict]) -> List[dict]:
    """Keep caption words monotonic and usable for both ASS burn-in and transcript preview."""
    cleaned = []
    for w in words or []:
        raw = str(w.get("word", "")).strip()
        if not raw:
            continue
        try:
            start_ms = int(float(w.get("startMs", 0)))
            end_ms = int(float(w.get("endMs", start_ms + 180)))
        except Exception:
            continue
        start_ms = max(0, start_ms)
        end_ms = max(start_ms + 90, end_ms)
        cleaned.append({"word": raw, "startMs": start_ms, "endMs": end_ms})

    cleaned.sort(key=lambda x: (x["startMs"], x["endMs"]))
    out = []
    last_end = 0
    seen = set()
    for w in cleaned:
        key = (w["word"].lower().strip(".,!?\"'"), w["startMs"] // 100)
        if key in seen:
            continue
        seen.add(key)
        start_ms = w["startMs"]
        end_ms = w["endMs"]
        if start_ms < last_end - 40:
            start_ms = last_end
            end_ms = max(start_ms + 120, end_ms)
        out.append({"word": w["word"], "startMs": start_ms, "endMs": end_ms})
        last_end = max(last_end, end_ms)
    return out


def response_captions_for_chunk(chunk: Chunk) -> List[dict]:
    """Return captions relative to the clip start, which is what the browser player/editor expects."""
    offset_ms = int(max(0.0, chunk.start) * 1000)
    captions = []
    for w in sanitize_word_timestamps(chunk.words):
        captions.append({
            "word": w["word"],
            "startMs": max(0, w["startMs"] - offset_ms),
            "endMs": max(90, w["endMs"] - offset_ms),
        })
    return captions


def source_captions_from_clip(clip: dict, source_start_sec: float) -> List[dict]:
    """Convert editor/player-relative captions back to source-relative timestamps for ASS rendering."""
    offset_ms = int(max(0.0, source_start_sec) * 1000)
    duration_ms = int(max(0.0, float(clip.get("endSec", 0)) - float(clip.get("startSec", 0))) * 1000)
    raw = []
    for w in clip.get("captions", []) or []:
        start_ms = int(float(w.get("startMs", 0)))
        end_ms = int(float(w.get("endMs", start_ms + 180)))
        # If captions already look source-relative, leave them; otherwise offset from clip start.
        looks_relative = duration_ms <= 0 or start_ms <= duration_ms + 2000
        raw.append({
            "word": w.get("word", ""),
            "startMs": start_ms + offset_ms if looks_relative else start_ms,
            "endMs": end_ms + offset_ms if looks_relative else end_ms,
        })
    return sanitize_word_timestamps(raw)


def get_duration(video_path: str) -> float:
    """Return video duration in seconds using ffprobe, or 0 when probing fails."""
    try:
        res = subprocess.run(
            [
                resolve_media_binary("FFPROBE_BINARY", "ffprobe"), "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", video_path
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return float((res.stdout or "0").strip() or 0)
    except Exception as e:
        logger.warning(f"Could not probe video duration for {video_path}: {e}")
        return 0.0

_MEDIA_PROBE_CACHE: "OrderedDict[Tuple[str, int, int], dict]" = OrderedDict()
_MEDIA_PROBE_LOCK = threading.Lock()


def probe_source_media(path: str) -> dict:
    """Return validated source-media metadata with bounded LRU cache to avoid redundant ffprobe spawns."""
    if not path or not os.path.isfile(path):
        raise RuntimeError("The source video file is missing or unavailable.")
    st = os.stat(path)
    size_bytes = st.st_size
    if size_bytes <= 1024:
        raise RuntimeError(f"The source video file is empty or incomplete ({size_bytes} bytes).")

    cache_key = (os.path.abspath(path), int(size_bytes), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))))
    with _MEDIA_PROBE_LOCK:
        cached = _MEDIA_PROBE_CACHE.get(cache_key)
        if cached:
            _MEDIA_PROBE_CACHE.move_to_end(cache_key)
            return dict(cached)

    ffprobe_bin = resolve_media_binary("FFPROBE_BINARY", "ffprobe")
    result = subprocess.run(
        [
            ffprobe_bin, "-v", "error",
            "-show_entries", "stream=codec_type,width,height:format=duration,format_name",
            "-of", "json", path,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        detail = (result.stderr or "ffprobe could not read the media file").strip()[-500:]
        raise RuntimeError(f"The source video is not readable: {detail}")

    payload = json.loads(result.stdout or "{}")
    streams = payload.get("streams") or []
    video_streams = [stream for stream in streams if stream.get("codec_type") == "video"]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    duration = float((payload.get("format") or {}).get("duration") or 0)
    if not video_streams:
        raise RuntimeError("The selected source does not contain a readable video stream.")
    if duration <= 0:
        raise RuntimeError("The selected source has an invalid or unavailable duration.")

    out_meta = {
        "path": path,
        "size_bytes": size_bytes,
        "duration": duration,
        "video_streams": len(video_streams),
        "audio_streams": len(audio_streams),
        "format_name": (payload.get("format") or {}).get("format_name"),
    }
    with _MEDIA_PROBE_LOCK:
        _MEDIA_PROBE_CACHE[cache_key] = dict(out_meta)
        _MEDIA_PROBE_CACHE.move_to_end(cache_key)
        while len(_MEDIA_PROBE_CACHE) > 128:
            _MEDIA_PROBE_CACHE.popitem(last=False)
    return out_meta


def validate_rendered_mp4(path: str, expected_min_duration: float = 0.5) -> None:
    if not os.path.exists(path):
        raise Exception("Rendered MP4 was not created")
    size = os.path.getsize(path)
    if size <= 1024:
        raise Exception(f"Rendered MP4 is too small ({size} bytes)")
    with open(path, "rb") as f:
        header = f.read(32)
        if b"ftyp" not in header:
            raise Exception("Rendered file does not look like an MP4")
        # Fast-start MP4 places moov right at the front; verify without spawning another ffprobe unless strict mode requested.
        if os.getenv("VALIDATE_RENDER_FFPROBE", "0").strip() != "1":
            f.seek(0)
            front = f.read(min(size, 262_144))
            if b"moov" in front:
                return
            if size > 262_144:
                f.seek(max(0, size - 262_144))
                if b"moov" in f.read():
                    return
            raise Exception("Rendered MP4 is missing its moov container header")

    ffprobe_bin = os.getenv("FFPROBE_BINARY") or shutil.which("ffprobe")
    if not ffprobe_bin:
        logger.warning("ffprobe is unavailable; using basic MP4 validation only.")
        return

    res = subprocess.run(
        [
            ffprobe_bin, "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=codec_type,width,height:format=duration",
            "-of", "json", path,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    probe = json.loads(res.stdout or "{}")
    streams = probe.get("streams") or []
    if not streams:
        raise Exception("Rendered MP4 has no video stream")
    width = int(streams[0].get("width") or 0)
    height = int(streams[0].get("height") or 0)
    duration = float((probe.get("format") or {}).get("duration") or 0)
    if width <= 0 or height <= 0:
        raise Exception("Rendered MP4 has invalid dimensions")
    if duration < expected_min_duration:
        raise Exception(f"Rendered MP4 duration is invalid ({duration:.2f}s)")

def render_worker_count(requested_clips: int) -> int:
    """Scale concurrent FFmpeg processes to physical cores so workers avoid CPU cache thrashing."""
    default_workers = str(max(1, min(3, (os.cpu_count() or 4) // 2)))
    configured = os.getenv("CLIP_RENDER_WORKERS", default_workers)
    try:
        workers = int(configured)
    except ValueError:
        workers = int(default_workers)
    workers = max(1, min(workers, 6))
    return min(workers, max(1, requested_clips))


def ffmpeg_threads_for_workers(worker_count: int) -> int:
    cores = max(2, int(os.cpu_count() or 4))
    return max(1, cores // max(1, worker_count))


def parse_duration_target(pref: str) -> Tuple[float, float, float]:
    """Returns (min_sec, target_sec, max_sec) based on user preference."""
    pref = (pref or "auto").lower().strip()
    if pref in ("15-30", "short", "<30", "15s-30s", "under30"):
        return 15.0, 25.0, 32.0
    elif pref in ("30-60", "medium", "standard", "30s-60s"):
        return 28.0, 45.0, 62.0
    elif pref in ("60-90", "long", "60s-90s"):
        return 58.0, 75.0, 92.0
    elif pref in ("90-120", "extended", "120", "2min", "90s-120s"):
        return 88.0, 105.0, 122.0
    else: # auto
        return 28.0, 45.0, 60.0

def transcribe(video_path: str, progress_cb=None) -> List[dict]:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured on the backend.")

    raw_out = []
    with tempfile.TemporaryDirectory(prefix="clipz-transcription-") as temp_dir:
        chunk_pattern = os.path.join(temp_dir, "audio_%04d.mp3")
        command = [
            resolve_media_binary("FFMPEG_BINARY", "ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
            "-threads", "4",
            "-i", video_path, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "libmp3lame", "-b:a", "24k", "-f", "segment", "-segment_time", "600",
            "-reset_timestamps", "1", chunk_pattern,
        ]
        extraction = subprocess.run(command, capture_output=True, text=True, timeout=180)
        if extraction.returncode != 0:
            detail = (extraction.stderr or "unknown FFmpeg error").strip()[-500:]
            raise RuntimeError(f"Could not extract audio from the video: {detail}")

        audio_chunks = sorted(
            os.path.join(temp_dir, name)
            for name in os.listdir(temp_dir)
            if name.startswith("audio_") and name.endswith(".mp3")
        )
        if not audio_chunks:
            raise RuntimeError("The video does not contain an audio track to transcribe.")

        if progress_cb:
            try:
                progress_cb(18, f"Transcribing speech ({len(audio_chunks)} audio segment{'s' if len(audio_chunks) != 1 else ''})...")
            except Exception:
                pass

        whisper_model = os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo").strip() or "whisper-large-v3-turbo"

        def _transcribe_single_chunk(chunk_tuple):
            chunk_index, audio_path = chunk_tuple
            client = Groq(api_key=api_key)
            with open(audio_path, "rb") as audio_file:
                try:
                    response = client.audio.transcriptions.create(
                        file=(os.path.basename(audio_path), audio_file),
                        model=whisper_model,
                        response_format="verbose_json",
                        timestamp_granularities=["word"],
                    )
                except Exception as turbo_err:
                    if whisper_model != "whisper-large-v3":
                        logger.warning(f"Turbo whisper fallback to whisper-large-v3: {turbo_err}")
                        audio_file.seek(0)
                        response = client.audio.transcriptions.create(
                            file=(os.path.basename(audio_path), audio_file),
                            model="whisper-large-v3",
                            response_format="verbose_json",
                            timestamp_granularities=["word"],
                        )
                    else:
                        raise
            data = response.model_dump() if hasattr(response, "model_dump") else response
            if not isinstance(data, dict):
                raise RuntimeError("Speech transcription returned an unsupported response.")
            return chunk_index, data

        indexed_chunks = list(enumerate(audio_chunks))
        if len(indexed_chunks) > 1:
            done_chunks = 0
            chunk_results = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(indexed_chunks))) as pool:
                futures = [pool.submit(_transcribe_single_chunk, item) for item in indexed_chunks]
                for future in concurrent.futures.as_completed(futures):
                    chunk_results.append(future.result())
                    done_chunks += 1
                    if progress_cb:
                        try:
                            pct = 18 + int((done_chunks / len(indexed_chunks)) * 22)
                            progress_cb(pct, f"Transcribing speech ({done_chunks}/{len(indexed_chunks)})...")
                        except Exception:
                            pass
            chunk_results.sort(key=lambda x: x[0])
        else:
            chunk_results = [_transcribe_single_chunk(indexed_chunks[0])]
            if progress_cb:
                try:
                    progress_cb(40, "Speech transcription complete.")
                except Exception:
                    pass

        for chunk_index, data in chunk_results:

            chunk_offset_ms = chunk_index * 600_000
            top_words = data.get("words") or []
            segments = data.get("segments") or []
            if top_words:
                timestamped_words = top_words
            else:
                timestamped_words = []
                for segment in segments:
                    segment_words = segment.get("words") or []
                    if segment_words:
                        timestamped_words.extend(segment_words)
                        continue

                    text = str(segment.get("text", "")).strip()
                    segment_words = text.split()
                    if not segment_words:
                        continue
                    segment_start = float(segment.get("start", 0.0) or 0.0)
                    segment_end = float(segment.get("end", segment_start) or segment_start)
                    word_duration = max(0.0, segment_end - segment_start) / len(segment_words)
                    timestamped_words.extend(
                        {
                            "word": word,
                            "start": segment_start + index * word_duration,
                            "end": segment_start + (index + 1) * word_duration,
                        }
                        for index, word in enumerate(segment_words)
                    )

            for word in timestamped_words:
                text = str(word.get("word", "")).strip()
                if not text:
                    continue
                start_ms = chunk_offset_ms + int(float(word.get("start", 0.0) or 0.0) * 1000)
                end_ms = chunk_offset_ms + int(float(word.get("end", 0.0) or 0.0) * 1000)
                raw_out.append({"word": text, "startMs": start_ms, "endMs": max(start_ms + 90, end_ms)})

    words = sanitize_word_timestamps(raw_out)
    if not words:
        raise RuntimeError("Speech recognition returned no words. Check that the video has clear speech.")
    return words

def semantic_chunks(words: List[dict], min_sec: float = 28.0, max_sec: float = 60.0) -> List[Chunk]:
    if not words:
        return []
    chunks: List[Chunk] = []
    buf: List[dict] = []
    c_start: Optional[int] = None
    last_end = words[0]["endMs"]

    def flush_slice(slice_words: List[dict]):
        if not slice_words:
            return
        dur = (slice_words[-1]["endMs"] - slice_words[0]["startMs"]) / 1000.0
        if dur >= max(5.0, min_sec * 0.3):
            # Subtle natural breath padding so first/last syllable is never clipped abruptly
            padded_start = max(0.0, (slice_words[0]["startMs"] / 1000.0) - 0.22)
            padded_end = (slice_words[-1]["endMs"] / 1000.0) + 0.32
            chunks.append(Chunk(
                start=padded_start,
                end=padded_end,
                text=" ".join(w["word"] for w in slice_words),
                words=list(slice_words),
            ))

    for w in words:
        if c_start is None:
            c_start = w["startMs"]
        buf.append(w)
        dur_s = (w["endMs"] - c_start) / 1000.0
        gap = w["startMs"] - last_end
        ends_sentence = w["word"].endswith((".", "!", "?"))

        if dur_s >= min_sec and (ends_sentence or gap > 900):
            flush_slice(buf)
            buf = []
            c_start = None
        elif dur_s >= max_sec:
            # Look back up to 14 words for a clean sentence boundary or pause so we never chop mid-sentence
            split_idx = len(buf)
            lookback_start = max(1, len(buf) - 14)
            for back_i in range(len(buf) - 1, lookback_start - 1, -1):
                cand_dur = (buf[back_i - 1]["endMs"] - c_start) / 1000.0
                if cand_dur < max(8.0, min_sec * 0.5):
                    break
                prev_word = buf[back_i - 1]["word"]
                pause_ms = buf[back_i]["startMs"] - buf[back_i - 1]["endMs"]
                if prev_word.endswith((".", "!", "?")) or pause_ms > 550:
                    split_idx = back_i
                    break
            flush_slice(buf[:split_idx])
            buf = buf[split_idx:]
            c_start = buf[0]["startMs"] if buf else None
        last_end = w["endMs"]

    flush_slice(buf)
    return chunks

def score(c: Chunk, min_sec: float = 15.0, max_sec: float = 125.0) -> Chunk:
    tl = c.text.lower(); dur = c.duration; pts = 68; reasons = []; hook = Hook.GENERAL
    if dur < (min_sec * 0.6) or dur > (max_sec * 1.3):
        c.score = 0; c.viable = False; return c

    hook_patterns = [
        (r"\b(nobody|no one) (talks about|tells you|knows)\b", Hook.SECRET, 24, "secret angle"),
        (r"\b(the|this) (real|hidden|ugly) truth\b", Hook.REVELATION, 24, "revelation payoff"),
        (r"\b(stop|avoid|never|mistake|wrong|danger|warning)\b", Hook.WARNING, 18, "clear warning"),
        (r"\b(how to|here'?s how|step by step|the way to)\b", Hook.TUTORIAL, 17, "actionable tutorial"),
        (r"\b(but|however|instead|actually|contrary|most people think)\b", Hook.CONTRARIAN, 16, "contrarian turn"),
        (r"\b(why|what if|did you know|guess what|imagine)\b", Hook.CURIOSITY, 15, "curiosity gap"),
        (r"\b(money|sales|revenue|profit|cost|price|paid|dollars?)\b", Hook.MONEY, 15, "money/value angle"),
        (r"\b(cried|angry|love|hate|fear|shocked|surprised|crazy|insane)\b", Hook.EMOTIONAL, 14, "emotional spike"),
    ]
    for pat, h, p, reason in hook_patterns:
        if re.search(pat, tl):
            pts += p
            hook = h
            reasons.append(reason)
            break

    word_count = len(re.findall(r"\w+", c.text))
    question_count = c.text.count("?")
    exclaim_count = c.text.count("!")
    if question_count:
        pts += min(10, question_count * 5)
        reasons.append("question-driven hook")
    if exclaim_count:
        pts += min(6, exclaim_count * 3)
        reasons.append("high-energy delivery")
    if re.search(r"\b\d+(\.\d+)?\b|%", tl):
        pts += 8
        reasons.append("specific number")
    if 22 <= dur <= 75:
        pts += 6
        reasons.append("platform-friendly length")
    elif dur < 18:
        pts -= 6
    if word_count >= 35:
        pts += 5
    if re.search(r"\b(subscribe|like and comment|follow for|link in bio)\b", tl):
        pts -= 18

    if not reasons:
        reasons = ["Clear speech segment with enough context"]

    c.score = min(99, max(50, pts)); c.hook = hook.value; c.reasons = reasons; c.viable = True
    return c

def select(scored: List[Chunk], n: int) -> List[Chunk]:
    pool = sorted([c for c in scored if c.viable], key=lambda x: -x.score)
    if not pool: pool = sorted(scored, key=lambda x: -x.score)
    sel: List[Chunk] = []; used: List[tuple] = []
    for c in pool:
        if len(sel) >= n: break
        # Avoid duplicate overlapping clips while allowing adjacent requested clips.
        if any(max(c.start, s) < min(c.end, e) for s, e in used): continue
        sel.append(c); used.append((c.start, c.end))
    sel.sort(key=lambda x: x.start)
    return sel

def fill_requested_chunks(chosen: List[Tuple[Chunk, str]], n: int, candidates: List[Chunk] = None) -> List[Tuple[Chunk, str]]:
    deduped: List[Tuple[Chunk, str]] = []
    used_initial: List[tuple] = []
    for chunk, title in chosen:
        if any(max(chunk.start, s) < min(chunk.end, e) for s, e in used_initial):
            continue
        deduped.append((chunk, title))
        used_initial.append((chunk.start, chunk.end))
    chosen = deduped
    if len(chosen) >= n:
        return chosen[:n]
    existing = [(c.start, c.end) for c, _ in chosen]
    # Rank remaining candidates by hook strength rather than picking chronological 00:00 segments
    ranked_pool = list(candidates or [])
    if ranked_pool:
        scored_pool = []
        for c in ranked_pool:
            c_eval = c if getattr(c, "score", 0) > 0 else score(Chunk(c.start, c.end, c.text, c.words))
            scored_pool.append((int(getattr(c_eval, "score", 0) or 0), c))
        scored_pool.sort(key=lambda item: (-item[0], item[1].start))
        fallback_pool = [item[1] for item in scored_pool]
    else:
        fallback_pool = []
    for fallback in fallback_pool:
        if len(chosen) >= n:
            break
        overlaps = any(max(fallback.start, s) < min(fallback.end, e) for s, e in existing)
        if overlaps:
            continue
        chosen.append((fallback, fallback.title()))
        existing.append((fallback.start, fallback.end))

    chosen.sort(key=lambda x: x[0].start)
    return chosen[:n]

_BRAND_LOGO_ID_RE = re.compile(r"^logo_[a-f0-9]{12}\.png$")
_HEX_COLOR_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")
_FILLER_TOKENS = frozenset({"um", "uh", "erm", "uhm", "hmm", "ah", "mhm"})

SUPPORTED_SUBTITLE_LANGUAGES: Dict[str, str] = {
    "auto": "Original",
    "original": "Original",
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "pt": "Portuguese",
    "de": "German",
    "ar": "Arabic",
    "hi": "Hindi",
}

CAPTION_STYLE_SPECS: Dict[str, Dict[str, Any]] = {
    "neon": {
        "font_size": 52, "primary": "&H00F2F4F7", "highlight": "&H0085C25E&",
        "outline_color": "&H00080A0D", "back_color": "&H80000000", "border_style": 1,
        "outline": 4.2, "shadow": 2.0, "margin_v": 255, "uppercase": False,
    },
    "yellow": {
        "font_size": 52, "primary": "&H00F2F4F7", "highlight": "&H0026D9FF&",
        "outline_color": "&H00080A0D", "back_color": "&H80000000", "border_style": 1,
        "outline": 4.2, "shadow": 2.0, "margin_v": 255, "uppercase": False,
    },
    "white": {
        "font_size": 52, "primary": "&H00EAECEF", "highlight": "&H00FFFFFF&",
        "outline_color": "&H00080A0D", "back_color": "&H80000000", "border_style": 1,
        "outline": 4.2, "shadow": 2.0, "margin_v": 255, "uppercase": False,
    },
    "hormozi": {
        "font_size": 52, "primary": "&H00FFFFFF", "highlight": "&H0026D9FF&",
        "outline_color": "&H00121418", "back_color": "&HD0101218", "border_style": 3,
        "outline": 8.0, "shadow": 0.0, "margin_v": 265, "uppercase": True,
    },
    "glass": {
        "font_size": 50, "primary": "&H00F2F4F7", "highlight": "&H0085C25E&",
        "outline_color": "&H9910141C", "back_color": "&H9910141C", "border_style": 3,
        "outline": 7.5, "shadow": 0.0, "margin_v": 250, "uppercase": False,
    },
    "fire": {
        "font_size": 52, "primary": "&H00FFF6F2", "highlight": "&H00365AFF&",
        "outline_color": "&H000C0A12", "back_color": "&H80000000", "border_style": 1,
        "outline": 4.6, "shadow": 2.2, "margin_v": 260, "uppercase": True,
    },
    "cyan": {
        "font_size": 52, "primary": "&H00F2F4F7", "highlight": "&H00FFE500&",
        "outline_color": "&H00081018", "back_color": "&H80000000", "border_style": 1,
        "outline": 4.4, "shadow": 2.0, "margin_v": 255, "uppercase": False,
    },
    "cinema": {
        "font_size": 44, "primary": "&H00ECEFF4", "highlight": "&H00B8D4F5&",
        "outline_color": "&H00101216", "back_color": "&H660A0C10", "border_style": 1,
        "outline": 2.6, "shadow": 1.4, "margin_v": 185, "uppercase": False,
    },
}


def normalize_brand_accent(raw: Optional[str]) -> str:
    m = _HEX_COLOR_RE.match(str(raw or "").strip())
    return f"#{m.group(1).upper()}" if m else ""


def _hex_to_ass_bgr(hex_color: str) -> str:
    m = _HEX_COLOR_RE.match(str(hex_color or "").strip())
    if not m:
        return "&H0085C25E&"
    h = m.group(1).upper()
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}&"


def resolve_brand_logo_path(logo_id: Optional[str]) -> Optional[str]:
    clean = str(logo_id or "").strip()
    if not _BRAND_LOGO_ID_RE.match(clean):
        return None
    path = os.path.join(BRAND_LOGOS_DIR, clean)
    if not os.path.exists(path) and modal_volume:
        try:
            modal_volume.reload()
        except Exception:
            pass
    return path if os.path.isfile(path) else None


def normalize_trim_mode(raw: Optional[str]) -> str:
    val = str(raw or "natural").strip().lower()
    return val if val in ("natural", "tight", "clean") else "natural"


def normalize_subtitle_language(raw: Optional[str]) -> str:
    val = str(raw or "auto").strip().lower()
    return val if val in SUPPORTED_SUBTITLE_LANGUAGES else "auto"


def compute_pacing_keep_segments(
    clip_start: float,
    clip_end: float,
    words: Optional[List[dict]],
    trim_mode: str = "natural",
) -> Tuple[List[Tuple[float, float]], List[dict]]:
    """
    Compact dead-air silences (>0.60s) and optional hesitation fillers while preserving
    exact ASS caption word sync on the edited timeline.
    """
    mode = normalize_trim_mode(trim_mode)
    dur = max(0.0, float(clip_end) - float(clip_start))
    if mode == "natural" or not words or dur < 4.0:
        return [(float(clip_start), float(clip_end))], list(words or [])

    window_words: List[dict] = []
    for w in words:
        w_text = str(w.get("word") or "").strip()
        if not w_text:
            continue
        w_s = float(w.get("startMs", 0)) / 1000.0
        w_e = max(w_s + 0.08, float(w.get("endMs", int(w_s * 1000) + 160)) / 1000.0)
        if w_e <= clip_start or w_s >= clip_end:
            continue
        cs = max(float(clip_start), w_s)
        ce = min(float(clip_end), max(cs + 0.06, w_e))
        if mode == "clean":
            tok = re.sub(r"[^a-zA-Z]", "", w_text).lower()
            if tok in _FILLER_TOKENS and (ce - cs) <= 0.75:
                continue
        window_words.append({"word": w_text, "s": cs, "e": ce})

    if len(window_words) < 4:
        return [(float(clip_start), float(clip_end))], list(words)

    raw_segs: List[List[float]] = []
    for item in window_words:
        pad_s = max(float(clip_start), item["s"] - 0.14)
        pad_e = min(float(clip_end), item["e"] + 0.14)
        if not raw_segs:
            raw_segs.append([pad_s, pad_e])
        elif pad_s - raw_segs[-1][1] <= 0.60:
            raw_segs[-1][1] = max(raw_segs[-1][1], pad_e)
        else:
            raw_segs.append([pad_s, pad_e])

    # Cap concat graph complexity cleanly (max 12 intervals) by merging shortest gaps first.
    while len(raw_segs) > 12:
        min_idx = min(range(len(raw_segs) - 1), key=lambda k: raw_segs[k + 1][0] - raw_segs[k][1])
        raw_segs[min_idx][1] = raw_segs[min_idx + 1][1]
        del raw_segs[min_idx + 1]

    segments = [(round(a, 3), round(b, 3)) for a, b in raw_segs if (b - a) >= 0.25]
    total_kept = sum(b - a for a, b in segments)
    if not segments or total_kept < 3.0 or (len(segments) == 1 and total_kept >= dur - 0.35) or total_kept >= dur - 0.35:
        return [(float(clip_start), float(clip_end))], list(words)

    offsets: List[float] = []
    acc = 0.0
    for s_k, e_k in segments:
        offsets.append(acc)
        acc += (e_k - s_k)

    remapped_words: List[dict] = []
    for item in window_words:
        mid = (item["s"] + item["e"]) / 2.0
        for idx, (s_k, e_k) in enumerate(segments):
            if s_k - 0.05 <= mid <= e_k + 0.05:
                rel_s = max(0.0, item["s"] - s_k)
                rel_e = min(e_k - s_k, max(rel_s + 0.08, item["e"] - s_k))
                out_s = offsets[idx] + rel_s
                out_e = offsets[idx] + rel_e
                remapped_words.append({
                    "word": item["word"],
                    "startMs": int(round(out_s * 1000)),
                    "endMs": int(round(out_e * 1000)),
                })
                break

    if len(remapped_words) < 3:
        return [(float(clip_start), float(clip_end))], list(words)
    return segments, remapped_words


def _remap_face_points_for_segments(face_pts: list, clip_start: float, segments: List[Tuple[float, float]]) -> list:
    if not face_pts or len(segments) <= 1:
        return face_pts
    offsets = []
    acc = 0.0
    for s_k, e_k in segments:
        offsets.append(acc)
        acc += (e_k - s_k)
    mapped = []
    for t_rel, x_norm in face_pts:
        t_abs = float(clip_start) + float(t_rel)
        for idx, (s_k, e_k) in enumerate(segments):
            if s_k <= t_abs <= e_k:
                mapped.append((round(offsets[idx] + (t_abs - s_k), 2), x_norm))
                break
    return mapped or face_pts


def translate_clip_words_preserve_timing(words: List[dict], target_language: str) -> List[dict]:
    """Translate clip subtitle phrases into target_language via Groq while preserving word timing slots."""
    lang_code = normalize_subtitle_language(target_language)
    target_name = SUPPORTED_SUBTITLE_LANGUAGES.get(lang_code, "Original")
    if target_name == "Original" or not words:
        return words
    api_key = (os.getenv("GROQ_API_KEY") or "").strip()
    if not api_key:
        return words

    # Group into natural 10-word / punctuation-delimited phrases so translation reads naturally.
    groups: List[List[dict]] = []
    cur: List[dict] = []
    for w in words:
        cur.append(w)
        txt = str(w.get("word") or "")
        if len(cur) >= 10 or re.search(r"[.!?,;]$", txt):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)

    phrases = [" ".join(str(x.get("word") or "").strip() for x in g).strip() for g in groups]
    if not phrases:
        return words

    try:
        client = Groq(api_key=api_key)
        prompt = (
            f"Translate each numbered subtitle line accurately into natural, punchy conversational {target_name}. "
            f"Keep line length concise for vertical video captions.\n"
            f"Input lines ({len(phrases)}): {json.dumps(phrases, ensure_ascii=False)}\n"
            'Respond ONLY with JSON object {"lines": ["translated 1", ...]} having the EXACT same array length.'
        )
        for model_name in resolve_groq_chat_models(client, env_var="CLIPZ_WRITING_MODEL")[:3]:
            try:
                comp = client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {"role": "system", "content": "Return compact valid JSON only matching the input count."},
                        {"role": "user", "content": prompt},
                    ],
                    response_format={"type": "json_object"},
                    temperature=0.3,
                    max_tokens=1024,
                )
                parsed = parse_json_object(comp.choices[0].message.content or "") or {}
                lines = parsed.get("lines")
                if isinstance(lines, list) and len(lines) == len(groups):
                    out_words: List[dict] = []
                    for g, tr_line in zip(groups, lines):
                        g_start = int(g[0].get("startMs", 0))
                        g_end = max(g_start + 150, int(g[-1].get("endMs", g_start + 300)))
                        tokens = str(tr_line or "").strip().split()
                        if not tokens:
                            out_words.extend(g)
                            continue
                        step = (g_end - g_start) / max(1, len(tokens))
                        for idx, tok in enumerate(tokens):
                            ws = int(round(g_start + idx * step))
                            we = int(round(g_start + (idx + 1) * step))
                            out_words.append({"word": tok, "startMs": ws, "endMs": max(ws + 60, we)})
                    if out_words:
                        return out_words
            except Exception:
                continue
    except Exception as exc:
        logger.warning("Subtitle translation skipped (%s): %s", target_name, exc)
    return words


def generate_ass_file(words: List[dict], clip_start_sec: float, ass_out_path: str, clip_end_sec: float = None, style: str = "neon", brand_accent: Optional[str] = None, kinetic_pop: bool = False, hook_title: str = ""):
    """Generate clean, readable ASS word-highlighted captions with 8 presets, optional kinetic pop animation, and top hook pill."""
    spec = CAPTION_STYLE_SPECS.get(str(style or "neon").strip().lower(), CAPTION_STYLE_SPECS["neon"])
    accent_norm = normalize_brand_accent(brand_accent)
    highlight_color = _hex_to_ass_bgr(accent_norm) if accent_norm else spec["highlight"]
    uppercase = bool(spec.get("uppercase"))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,{spec["font_size"]},{spec["primary"]},{highlight_color},{spec["outline_color"]},{spec["back_color"]},-1,0,0,0,100,100,0.4,0,{spec["border_style"]},{spec["outline"]},{spec["shadow"]},2,46,46,{spec["margin_v"]},1
Style: HookTitle,DejaVu Sans,34,&H00FFFFFF,{highlight_color},&H000E1117,&HD80E1117,-1,0,0,0,100,100,0.3,0,3,8,0,8,54,54,96,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines_events = []
    clip_end_sec = clip_end_sec if clip_end_sec is not None else float("inf")
    clip_duration = max(0.1, clip_end_sec - clip_start_sec) if clip_end_sec != float("inf") else float("inf")

    # 1. Filter and normalize tokens cleanly inside the clip boundary
    clip_words = []
    seen = set()
    contraction_suffixes = {"'s", "'t", "'re", "'ve", "'ll", "'d", "'m", "n't"}
    for w in words or []:
        raw_word = str(w.get("word", "")).strip()
        if not raw_word:
            continue
        raw_start_s = float(w.get("startMs", 0)) / 1000.0
        raw_end_s = float(w.get("endMs", int(raw_start_s * 1000) + 180)) / 1000.0
        if raw_end_s <= clip_start_sec or raw_start_s >= clip_end_sec:
            continue
        w_start = max(0.0, raw_start_s - clip_start_sec)
        w_end = min(clip_duration, max(w_start + 0.12, raw_end_s - clip_start_sec))

        if clip_words and (raw_word.lower() in contraction_suffixes or raw_word in {".", ",", "!", "?", ";", ":"}):
            clip_words[-1]["word"] = clip_words[-1]["word"] + raw_word
            clip_words[-1]["end"] = max(clip_words[-1]["end"], w_end)
            continue

        dedupe_key = (raw_word.lower(), round(w_start, 2))
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        clip_words.append({"word": raw_word, "start": w_start, "end": w_end})

    if not clip_words:
        raise Exception("No caption words overlap this clip window")

    clip_words.sort(key=lambda x: x["start"])

    def format_time(sec):
        total_cs = max(0, int(round(sec * 100)))
        hrs, remainder = divmod(total_cs, 360000)
        mins, remainder = divmod(remainder, 6000)
        secs, cs = divmod(remainder, 100)
        return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"

    def ass_escape(text: str) -> str:
        return (
            text.replace("\\", "\\\\")
            .replace("{", "")
            .replace("}", "")
            .replace("\n", " ")
            .strip()
        )

    # 2. Group into punchy 2-3 word phrases (<=22 chars) so captions read cleanly in mobile vertical view.
    groups = []
    group = []
    for word in clip_words:
        if group:
            phrase = " ".join(item["word"] for item in group)
            pause = word["start"] - group[-1]["end"]
            punctuation = re.search(r"[.!?,;:…][\"')\]]?$", group[-1]["word"])
            if len(group) >= 3 or pause > 0.55 or punctuation or (len(phrase) + len(word["word"]) + 1 > 22):
                groups.append(group)
                group = []
        group.append(word)
    if group:
        groups.append(group)

    clean_hook = ass_escape(re.sub(r"\s+", " ", str(hook_title or "").strip()))[:48]
    if kinetic_pop and clean_hook and clip_duration >= 4.5:
        lines_events.append(
            f"Dialogue: 1,0:00:00.15,0:00:03.65,HookTitle,,0,0,0,,{{\\fad(180,240)}}{clean_hook}"
        )

    for g_idx, group in enumerate(groups):
        next_group_start = groups[g_idx + 1][0]["start"] if g_idx + 1 < len(groups) else None
        for idx, active_w in enumerate(group):
            t_start = active_w["start"]
            if idx + 1 < len(group):
                # Hold steady until the next word within the phrase so the card never flickers off.
                t_end = max(t_start + 0.12, group[idx + 1]["start"])
            else:
                natural_end = max(t_start + 0.18, active_w["end"])
                if next_group_start is not None and 0 < (next_group_start - natural_end) <= 0.45:
                    t_end = next_group_start
                else:
                    t_end = natural_end

            if t_start >= clip_duration:
                break
            t_end = min(clip_duration, t_end)
            if t_end <= t_start:
                t_end = min(clip_duration, t_start + 0.15)
            if t_end <= t_start:
                continue

            formatted_words = []
            for j, w in enumerate(group):
                raw_piece = ass_escape(w["word"])
                word_str = raw_piece.upper() if uppercase else raw_piece
                if not word_str:
                    continue
                if j == idx:
                    if kinetic_pop:
                        formatted_words.append(
                            f"{{\\b1\\c{highlight_color}\\fscx92\\fscy92\\t(0,65,\\fscx112\\fscy112)\\t(65,135,\\fscx106\\fscy106)}}{word_str}{{\\r}}"
                        )
                    else:
                        formatted_words.append(f"{{\\b1\\c{highlight_color}\\fscx108\\fscy108}}{word_str}{{\\r}}")
                else:
                    formatted_words.append(word_str)

            line_text = " ".join(formatted_words)
            lines_events.append(f"Dialogue: 0,{format_time(t_start)},{format_time(t_end)},Default,,0,0,0,,{line_text}")

    if not lines_events:
        raise Exception("No caption events generated for clip window")

    with open(ass_out_path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(lines_events))

# ============================================================================
# TIER 3: DELIVERY LAYER (FFmpeg OpenCV Face-Tracking Crop & Supabase)
# ============================================================================
_DNN_FACE_TLS = threading.local()
_DNN_PROTO_PATH = "/opt/clipz_models/deploy.prototxt"
_DNN_MODEL_PATH = "/opt/clipz_models/res10_300x300_ssd_iter_140000_fp16.caffemodel"


def _get_thread_dnn_face_net():
    """Return a thread-local OpenCV Res10 SSD face detector when baked into the container."""
    cached = getattr(_DNN_FACE_TLS, "net", None)
    if cached is not None:
        return None if cached is False else cached
    try:
        import cv2
        if os.path.isfile(_DNN_PROTO_PATH) and os.path.isfile(_DNN_MODEL_PATH):
            net = cv2.dnn.readNetFromCaffe(_DNN_PROTO_PATH, _DNN_MODEL_PATH)
            _DNN_FACE_TLS.net = net
            return net
    except Exception as exc:
        logger.debug("DNN face net unavailable, using Haar fallback: %s", exc)
    _DNN_FACE_TLS.net = False
    return None


def analyze_face_centers(vpath: str, start_sec: float, end_sec: float, sample_fps: float = 1.5, aspect_ratio: str = "9:16", meta_out: Optional[dict] = None) -> list:
    """Track active speaker face center (DNN Res10 primary + Haar fallback, margin-safe clamp & 2-speaker split detection)."""
    try:
        import cv2
        import numpy as np
        if not os.path.exists(vpath):
            return []

        dnn_net = _get_thread_dnn_face_net()
        frontal_path = cv2.data.haarcascades + 'haarcascade_frontalface_default.xml'
        alt2_path = cv2.data.haarcascades + 'haarcascade_frontalface_alt2.xml'
        profile_path = cv2.data.haarcascades + 'haarcascade_profileface.xml'

        frontal_cascade = cv2.CascadeClassifier(frontal_path) if os.path.exists(frontal_path) else None
        alt2_cascade = cv2.CascadeClassifier(alt2_path) if os.path.exists(alt2_path) else None
        profile_cascade = cv2.CascadeClassifier(profile_path) if os.path.exists(profile_path) else None

        if not dnn_net and not frontal_cascade and not alt2_cascade and not profile_cascade:
            return []

        cap = cv2.VideoCapture(vpath)
        if not cap.isOpened():
            return []

        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        orig_w = cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920.0
        orig_h = cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080.0
        target_w = min(480, int(orig_w))
        scale = target_w / max(1.0, orig_w)
        target_h = max(1, int(orig_h * scale))
        width = float(target_w)
        height_f = float(target_h)

        ratio_num = 1.0 if (aspect_ratio or "9:16").strip() == "1:1" else (9.0 / 16.0)
        crop_width_norm = min(0.95, max(0.22, (orig_h * ratio_num) / max(1.0, orig_w)))

        start_frame = int(start_sec * fps)
        end_frame = int(end_sec * fps)
        frame_step = max(1, int(fps / sample_fps))

        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
        current_frame = start_frame
        points = []
        prev_gray = None
        tracked_x = None
        split_left_xs = []
        split_right_xs = []
        sampled_frames = 0

        while current_frame <= end_frame:
            ret, frame = cap.read()
            if not ret:
                break
            sampled_frames += 1
            t_rel = (current_frame - start_frame) / fps
            small = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_LINEAR) if scale < 0.99 else frame
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

            faces = []
            if dnn_net is not None:
                try:
                    blob = cv2.dnn.blobFromImage(small, 1.0, (300, 300), (104.0, 177.0, 123.0))
                    dnn_net.setInput(blob)
                    dets = dnn_net.forward()
                    for idx_d in range(dets.shape[2]):
                        conf = float(dets[0, 0, idx_d, 2])
                        if conf < 0.45:
                            continue
                        fx1 = int(max(0.0, min(1.0, float(dets[0, 0, idx_d, 3]))) * width)
                        fy1 = int(max(0.0, min(1.0, float(dets[0, 0, idx_d, 4]))) * height_f)
                        fx2 = int(max(0.0, min(1.0, float(dets[0, 0, idx_d, 5]))) * width)
                        fy2 = int(max(0.0, min(1.0, float(dets[0, 0, idx_d, 6]))) * height_f)
                        fw = fx2 - fx1
                        fh = fy2 - fy1
                        if fw >= 14 and fh >= 16:
                            faces.append((fx1, fy1, fw, fh))
                except Exception:
                    faces = []

            if not faces and frontal_cascade:
                faces = list(frontal_cascade.detectMultiScale(gray, scaleFactor=1.18, minNeighbors=4, minSize=(18, 18)))
            if not faces and alt2_cascade:
                faces = list(alt2_cascade.detectMultiScale(gray, scaleFactor=1.18, minNeighbors=3, minSize=(18, 18)))
            if not faces and profile_cascade:
                profiles = profile_cascade.detectMultiScale(gray, scaleFactor=1.18, minNeighbors=3, minSize=(18, 18))
                if len(profiles) > 0:
                    faces = list(profiles)
                else:
                    gray_flipped = cv2.flip(gray, 1)
                    left_profiles = profile_cascade.detectMultiScale(gray_flipped, scaleFactor=1.18, minNeighbors=3, minSize=(18, 18))
                    if len(left_profiles) > 0:
                        frame_w = gray.shape[1]
                        faces = [(frame_w - (px + pw), py, pw, ph) for (px, py, pw, ph) in left_profiles]

            bg_med_motion = 0.0
            if prev_gray is not None:
                try:
                    bg_med_motion = float(np.median(cv2.absdiff(gray, prev_gray)))
                except Exception:
                    bg_med_motion = 0.0

            if len(faces) > 0:
                frame_area = float(small.shape[0] * small.shape[1])
                face_scores = []
                for x, y, w, h in faces:
                    raw_cx = (x + w / 2.0) / width
                    fw_norm = w / width
                    safe_pad = max(0.06, min(0.20, fw_norm * 0.65))
                    center_x = min(1.0 - safe_pad, max(safe_pad, raw_cx))
                    size_score = min(1.0, (w * h) / max(1.0, frame_area * 0.08))
                    center_score = 1.0 - min(1.0, abs(center_x - 0.5) * 2.0)
                    continuity_score = 1.0 - min(1.0, abs(center_x - tracked_x) * 2.6) if tracked_x is not None else center_score
                    motion_score = 0.0
                    if prev_gray is not None:
                        mouth_y1 = y + int(h * 0.52)
                        mouth_y2 = min(gray.shape[0], y + h)
                        mouth_x1 = max(0, x)
                        mouth_x2 = min(gray.shape[1], x + w)
                        curr_roi = gray[mouth_y1:mouth_y2, mouth_x1:mouth_x2]
                        prev_roi = prev_gray[mouth_y1:mouth_y2, mouth_x1:mouth_x2]
                        if curr_roi.size and prev_roi.shape == curr_roi.shape:
                            raw_mouth = float(np.mean(cv2.absdiff(curr_roi, prev_roi)))
                            net_mouth = max(0.0, raw_mouth - (bg_med_motion * 0.85))
                            motion_score = min(1.0, net_mouth / 11.0)
                    score_val = (motion_score * 0.48) + (continuity_score * 0.30) + (size_score * 0.14) + (center_score * 0.08)
                    face_scores.append((score_val, center_x, motion_score, w * h))

                ranked = sorted(face_scores, key=lambda item: item[0], reverse=True)
                best_score, best_x, _best_motion, _ = ranked[0]
                center_x_norm = best_x

                if len(ranked) >= 2:
                    min_center = min(item[1] for item in ranked)
                    max_center = max(item[1] for item in ranked)
                    group_span = max_center - min_center
                    # Only frame two faces together if both fit comfortably inside the vertical crop!
                    # Never average far-apart podcast seats (which would point the camera at empty background).
                    if group_span <= crop_width_norm * 0.42:
                        center_x_norm = min(0.95, max(0.05, (min_center + max_center) / 2.0))
                    else:
                        if min_center <= 0.48 and max_center >= 0.52 and group_span >= crop_width_norm * 0.72:
                            split_left_xs.append(min_center)
                            split_right_xs.append(max_center)
                        if tracked_x is not None:
                            # Hysteresis: stay on current speaker unless a different face shows clearly stronger speaking motion.
                            stay_cand = min(ranked, key=lambda item: abs(item[1] - tracked_x))
                            if abs(stay_cand[1] - tracked_x) <= crop_width_norm * 0.35 and (best_score - stay_cand[0]) < 0.09:
                                center_x_norm = stay_cand[1]

                tracked_x = center_x_norm
                points.append((t_rel, center_x_norm))
            elif tracked_x is not None:
                points.append((t_rel, tracked_x))
            elif prev_gray is not None:
                # Upper-frame motion centroid fallback when faces are turned side-on / not matched yet
                upper_h = max(1, int(gray.shape[0] * 0.70))
                diff = cv2.absdiff(gray[:upper_h, :], prev_gray[:upper_h, :])
                col_energy = np.mean(diff, axis=0)
                if float(np.max(col_energy)) > 6.0 and float(np.sum(col_energy)) > 1.0:
                    xs_idx = np.arange(gray.shape[1], dtype=np.float32)
                    motion_cx = float(np.sum(xs_idx * col_energy) / np.sum(col_energy)) / width
                    points.append((t_rel, min(0.90, max(0.10, motion_cx))))

            prev_gray = gray
            target_next = current_frame + frame_step
            if target_next > end_frame:
                break
            while current_frame + 1 < target_next:
                if not cap.grab():
                    current_frame = end_frame
                    break
                current_frame += 1
            current_frame += 1
        cap.release()

        if isinstance(meta_out, dict):
            is_widescreen = orig_w >= orig_h * 1.45
            if is_widescreen and aspect_ratio == "9:16" and sampled_frames >= 4 and len(split_left_xs) >= max(4, int(sampled_frames * 0.42)):
                l_med = sorted(split_left_xs)[len(split_left_xs) // 2]
                r_med = sorted(split_right_xs)[len(split_right_xs) // 2]
                meta_out["split_pair"] = (
                    min(0.42, max(0.14, float(l_med))),
                    max(0.58, min(0.86, float(r_med))),
                )
        return points
    except Exception as e:
        logger.warning(f"OpenCV face tracking error: {e}")
        return []

def build_dynamic_crop_x_expr(points: List[Tuple[float, float]], tracking_mode: str = "smart", cut_threshold: float = 0.18) -> str:
    """
    Build FFmpeg dynamic crop X expression from tracked face points:
    - 'smart' (default): smooth pan for small speaker motion (<18% frame width), clean instant cut when switching speakers (>=18%).
    - 'pan': continuous smooth linear interpolation across all movement.
    - 'center': static centered crop.
    """
    mode = (tracking_mode or "smart").strip().lower()
    if mode == "center" or not points:
        return "(in_w-out_w)/2"
    smoothed = []
    curr_bin = None
    bin_vals = []
    for t, x_norm in points:
        t_sec = int(t)
        if curr_bin is None: curr_bin = t_sec
        if t_sec == curr_bin:
            bin_vals.append(x_norm)
        else:
            smoothed.append((curr_bin, sum(bin_vals) / len(bin_vals)))
            curr_bin = t_sec
            bin_vals = [x_norm]
    if bin_vals and curr_bin is not None:
        smoothed.append((curr_bin, sum(bin_vals) / len(bin_vals)))
    if not smoothed: return "(in_w-out_w)/2"

    # Suppress micro-jitter from Haar face boxes (<4.5% frame width) so stationary speakers stay razor-sharp.
    deadband = 0.045 if mode == "smart" else 0.025
    stabilized = [smoothed[0]]
    for t_s, x_val in smoothed[1:]:
        prev_x = stabilized[-1][1]
        stabilized.append((t_s, prev_x if abs(x_val - prev_x) < deadband else x_val))
    smoothed = stabilized

    if len(smoothed) >= 3:
        ts = [s[0] for s in smoothed]
        xs = [s[1] for s in smoothed]
        xs_smooth = [xs[0]]
        for i in range(1, len(xs) - 1):
            # In smart mode, never blur across an intentional speaker switch cut
            if mode == "smart" and (abs(xs[i] - xs[i - 1]) >= cut_threshold or abs(xs[i + 1] - xs[i]) >= cut_threshold):
                xs_smooth.append(xs[i])
            else:
                xs_smooth.append((xs[i - 1] + xs[i] + xs[i + 1]) / 3.0)
        xs_smooth.append(xs[-1])
        smoothed = list(zip(ts, xs_smooth))

    expr_parts = []
    for i, (t_sec, norm_x) in enumerate(smoothed):
        target_x = f"min(max(0,in_w*{norm_x:.4f}-out_w/2),in_w-out_w)"
        if i + 1 < len(smoothed):
            t_next, norm_next = smoothed[i + 1]
            dur = t_next - t_sec
            is_speaker_cut = (mode == "smart" and abs(norm_next - norm_x) >= cut_threshold)
            if dur > 0 and not is_speaker_cut:
                x_next = f"min(max(0,in_w*{norm_next:.4f}-out_w/2),in_w-out_w)"
                alpha = f"min(1,(t-{t_sec:.1f})/{dur:.1f})"
                lerp_x = f"lerp({target_x},{x_next},{alpha})"
                expr_parts.append((t_sec, lerp_x))
                continue
        expr_parts.append((t_sec, target_x))

    expr = "(in_w-out_w)/2"
    # Build inside-out (earliest first -> latest outermost) so FFmpeg's top-down
    # if(gte(t, T), ...) matches the latest elapsed keyframe instead of always
    # matching t >= 0.0 on every frame.
    for t_sec, val in expr_parts:
        expr = f"if(gte(t,{t_sec:.1f}),{val},{expr})"
    return expr

def upload_user_clip_to_supabase(local_path: str, user_id: str, access_token: str) -> Optional[str]:
    if not (SUPABASE_URL and SUPABASE_KEY and user_id and access_token):
        return None
    object_path = f"{user_id}/{os.path.basename(local_path)}"
    url = f"{SUPABASE_URL.rstrip('/')}/storage/v1/object/clips/{object_path}"
    try:
        with open(local_path, "rb") as f:
            res = requests.post(
                url,
                headers={
                    "apikey": SUPABASE_KEY,
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                    "x-upsert": "true",
                },
                data=f,
                timeout=120,
            )
        if res.status_code >= 400:
            logger.warning(f"Supabase user clip upload failed ({res.status_code}): {res.text[:300]}")
            return None
        return f"{SUPABASE_URL.rstrip('/')}/storage/v1/object/public/clips/{object_path}"
    except Exception as e:
        logger.warning(f"Supabase user clip upload error: {e}")
        return None

def transcode_and_upload(src: str, start: float, end: float, out: str, words: List[dict] = None, burn_captions: bool = False, caption_style: str = "neon", user_id: str = None, access_token: str = None, aspect_ratio: str = "9:16", tracking_mode: str = "smart", source_info: Optional[dict] = None, ffmpeg_threads: int = 2, trim_mode: str = "natural", subtitle_language: str = "auto", brand_logo_id: Optional[str] = None, brand_accent: Optional[str] = None, motion_effect: str = "kinetics", broll_mode: str = "off", broll_query: str = "", broll_topic: str = "", broll_id: str = "", hook_title: str = "", broll_cues: Optional[List[dict]] = None) -> str:
    """Render a crisp 1080p clip with de-jittered speaker crop / auto 2-speaker split-screen, clean audio fades, multi-beat B-roll cutaways, motion kinetics, brand logo, and translated ASS captions."""
    norm_trim = normalize_trim_mode(trim_mode)
    norm_lang = normalize_subtitle_language(subtitle_language)
    norm_motion = broll_engine.normalize_motion_effect(motion_effect)
    norm_broll = broll_engine.normalize_broll_mode(broll_mode)
    kinetic_pop = norm_motion in ("kinetics", "cinematic", "punch")

    keep_segments, compacted_words = compute_pacing_keep_segments(start, end, words, trim_mode=norm_trim)
    is_compacted = len(keep_segments) > 1 or (keep_segments and abs((keep_segments[0][1] - keep_segments[0][0]) - (end - start)) > 0.35)
    total_dur = max(1.0, sum(e_k - s_k for s_k, e_k in keep_segments))

    # 1. Analyze face positions for dynamic speaker tracking or automatic 2-speaker split-screen
    face_meta: Dict[str, Any] = {}
    split_pair: Optional[Tuple[float, float]] = None
    if (aspect_ratio or "9:16") == "16:9" or (tracking_mode or "smart") == "center":
        crop_x_expr = "(in_w-out_w)/2"
    else:
        face_pts = analyze_face_centers(src, start, end, aspect_ratio=aspect_ratio, meta_out=face_meta)
        if is_compacted:
            face_pts = _remap_face_points_for_segments(face_pts, start, keep_segments)
        crop_x_expr = build_dynamic_crop_x_expr(face_pts, tracking_mode=tracking_mode)
        if (aspect_ratio or "9:16") == "9:16" and (tracking_mode or "smart") == "smart" and face_meta.get("split_pair"):
            split_pair = face_meta["split_pair"]
            logger.info("Two-speaker split-screen activated: left=%.2f right=%.2f", split_pair[0], split_pair[1])
        else:
            logger.info(f"OpenCV Face Tracking ({tracking_mode}) generated {len(face_pts)} face samples. Crop X expr: {crop_x_expr[:60]}...")

    # 2. Generate ASS subtitles when captions are enabled (after compaction & optional translation).
    ass_path = out + ".ass"
    use_subtitles = False
    if burn_captions:
        active_words = list(compacted_words if is_compacted else (words or []))
        if not active_words:
            raise Exception("Captions were requested, but no timestamped words were available.")
        if norm_lang not in ("auto", "original"):
            active_words = translate_clip_words_preserve_timing(active_words, norm_lang)
        if is_compacted:
            generate_ass_file(active_words, 0.0, ass_path, total_dur, style=caption_style, brand_accent=brand_accent, kinetic_pop=kinetic_pop, hook_title=hook_title)
        else:
            generate_ass_file(active_words, start, ass_path, end, style=caption_style, brand_accent=brand_accent, kinetic_pop=kinetic_pop, hook_title=hook_title)
        use_subtitles = os.path.exists(ass_path)

    logo_path = resolve_brand_logo_path(brand_logo_id)
    broll_cutaways: List[Dict[str, object]] = []
    if (norm_broll != "off" or broll_id) and total_dur >= 6.5:
        try:
            broll_cutaways = broll_engine.resolve_broll_cutaways(
                broll_cues,
                broll_query,
                os.path.join(BROLL_DIR, "stock_cache"),
                clip_dur=total_dur,
                broll_mode=norm_broll,
                custom_broll_id=broll_id,
                custom_topic=broll_topic,
                broll_dir=BROLL_DIR,
                aspect_ratio=aspect_ratio or "9:16",
                modal_volume=modal_volume,
            )
        except Exception as br_err:
            logger.warning("B-roll asset resolution skipped safely: %s", br_err)

    target_w, target_h = (1080, 1080) if (aspect_ratio or "9:16") == "1:1" else ((1920, 1080) if aspect_ratio == "16:9" else (1080, 1920))
    crop_filter = quality_frame_filter(crop_x_expr, aspect_ratio=aspect_ratio)
    escaped_ass = ass_path.replace("\\", "/").replace(":", "\\:")
    threads_arg = str(max(1, int(ffmpeg_threads or 2)))

    def run_render(filter_crop: str, label: str, allow_complex: bool = True):
        has_audio = True
        try:
            info = source_info or probe_source_media(src)
            has_audio = info.get("audio_streams", 0) > 0
        except Exception:
            has_audio = True

        ffmpeg_bin = resolve_media_binary("FFMPEG_BINARY", "ffmpeg")
        use_split_screen = bool(allow_complex and split_pair and (aspect_ratio or "9:16") == "9:16")
        wants_complex = allow_complex and (
            use_split_screen
            or len(keep_segments) > 1
            or bool(logo_path)
            or bool(broll_cutaways)
            or norm_motion in ("cinematic", "punch")
        )
        fade_out_st = max(0.30, total_dur - 0.10)
        if not wants_complex:
            seg_s, seg_e = keep_segments[0] if keep_segments else (start, end)
            seg_dur = max(1.0, seg_e - seg_s)
            single_fade_out = max(0.30, seg_dur - 0.10)
            vf_single = f"{filter_crop},subtitles='{escaped_ass}',fps=30" if use_subtitles else f"{filter_crop},fps=30"
            audio_args = (
                [
                    "-af", f"asetpts=PTS-STARTPTS,dynaudnorm=f=150:g=15:p=0.9,afade=t=in:st=0:d=0.045,afade=t=out:st={single_fade_out:.3f}:d=0.10",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                ]
                if has_audio else ["-an"]
            )
            cmd = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-threads", threads_arg,
                "-ss", str(max(0.0, seg_s - 1.5)), "-i", src,
                "-ss", str(min(1.5, seg_s)), "-t", str(seg_dur),
                "-vf", vf_single, *render_quality_args(),
                *audio_args, "-movflags", "+faststart", "-pix_fmt", "yuv420p", out,
            ]
        else:
            in_seek = max(0.0, float(start) - 1.5)
            max_e = max(e_k for _, e_k in keep_segments)
            read_dur = max(2.0, (max_e - in_seek) + 1.0)
            fc_parts: List[str] = []
            if len(keep_segments) > 1:
                concat_ins = []
                for k, (s_k, e_k) in enumerate(keep_segments):
                    rs = max(0.0, s_k - in_seek)
                    re_ = max(rs + 0.25, e_k - in_seek)
                    seg_len = max(0.25, re_ - rs)
                    seg_fo = max(0.05, seg_len - 0.020)
                    fc_parts.append(f"[0:v]trim=start={rs:.3f}:end={re_:.3f},setpts=PTS-STARTPTS[vk{k}]")
                    if has_audio:
                        fc_parts.append(
                            f"[0:a]atrim=start={rs:.3f}:end={re_:.3f},asetpts=PTS-STARTPTS,"
                            f"afade=t=in:st=0:d=0.020,afade=t=out:st={seg_fo:.3f}:d=0.020[ak{k}]"
                        )
                        concat_ins.append(f"[vk{k}][ak{k}]")
                    else:
                        concat_ins.append(f"[vk{k}]")
                a_cnt = 1 if has_audio else 0
                a_out = "[acomp]" if has_audio else ""
                fc_parts.append(f"{''.join(concat_ins)}concat=n={len(keep_segments)}:v=1:a={a_cnt}[vraw]{a_out}")
                video_in = "[vraw]"
            else:
                seg_s, seg_e = keep_segments[0]
                rs = max(0.0, seg_s - in_seek)
                re_ = max(rs + 1.0, seg_e - in_seek)
                fc_parts.append(f"[0:v]trim=start={rs:.3f}:end={re_:.3f},setpts=PTS-STARTPTS[vraw]")
                if has_audio:
                    fc_parts.append(f"[0:a]atrim=start={rs:.3f}:end={re_:.3f},asetpts=PTS-STARTPTS[acomp]")
                video_in = "[vraw]"

            crop_grade = ",eq=contrast=1.06:saturation=1.12:brightness=0.01,vignette=angle=PI/7" if norm_motion == "cinematic" else ""
            if use_split_screen and split_pair:
                lx, rx = split_pair
                fc_parts.append(f"{video_in}split=2[vsl][vsr]")
                fc_parts.append(
                    f"[vsl]crop=w='min(iw*0.48,ih*0.80*1080/958)':h='ih*0.80':"
                    f"x='min(max(0,iw*{lx:.4f}-ow/2),iw-ow)':y='max(0,ih*0.04)',"
                    f"scale=1080:958:flags=lanczos,unsharp=5:5:0.75:5:5:0.0,setsar=1,"
                    f"pad=1080:962:0:0:#0f1318[vtop]"
                )
                fc_parts.append(
                    f"[vsr]crop=w='min(iw*0.48,ih*0.80*1080/958)':h='ih*0.80':"
                    f"x='min(max(0,iw*{rx:.4f}-ow/2),iw-ow)':y='max(0,ih*0.04)',"
                    f"scale=1080:958:flags=lanczos,unsharp=5:5:0.75:5:5:0.0,setsar=1[vbot]"
                )
                fc_parts.append(f"[vtop][vbot]vstack=inputs=2{crop_grade}[vcrop]")
            else:
                fc_parts.append(f"{video_in}{filter_crop}{crop_grade}[vcrop]")
            cur_v = "[vcrop]"

            if (not use_split_screen) and norm_motion == "punch" and total_dur >= 10.0:
                fc_parts.append(
                    f"{cur_v}split=2[vnorm][vfz];"
                    f"[vfz]crop=iw*0.92:ih*0.92:(iw-ow)/2:(ih-oh)/2,scale={target_w}:{target_h}:flags=lanczos[vzoom];"
                    f"[vnorm][vzoom]overlay=0:0:enable='between(mod(t,12),5.0,10.5)'[vpunch]"
                )
                cur_v = "[vpunch]"

            cmd = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-threads", threads_arg,
                "-ss", str(in_seek), "-t", str(read_dur), "-i", src,
            ]
            next_in_idx = 1

            for br_i, cutaway in enumerate(broll_cutaways[:2]):
                b_path = str(cutaway["path"])
                b_is_img = bool(cutaway["is_image"])
                b_start = float(cutaway["start_sec"])
                b_dur = float(cutaway["dur_sec"])
                if b_dur < 1.8:
                    continue
                b_end = round(b_start + b_dur, 2)
                b_idx = next_in_idx
                next_in_idx += 1
                if b_is_img:
                    cmd.extend(["-loop", "1", "-framerate", "30", "-t", f"{b_dur + 0.5:.2f}", "-i", b_path])
                    zw = int(target_w * 1.16)
                    zh = int(target_h * 1.16)
                    d_frames = max(60, int(round(b_dur * 30)) + 8)
                    fc_parts.append(
                        f"[{b_idx}:v]scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
                        f"crop={zw}:{zh},"
                        f"zoompan=z='min(1+0.0014*on,1.14)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={d_frames}:fps=30:s={target_w}x{target_h},"
                        f"setsar=1,trim=0:{b_dur:.3f},setpts=PTS-STARTPTS+{b_start:.3f}/TB[bv_{br_i}]"
                    )
                else:
                    cmd.extend(["-stream_loop", "-1", "-t", f"{b_dur + 0.5:.2f}", "-i", b_path])
                    fc_parts.append(
                        f"[{b_idx}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                        f"crop={target_w}:{target_h},fps=30,setsar=1,trim=0:{b_dur:.3f},setpts=PTS-STARTPTS+{b_start:.3f}/TB[bv_{br_i}]"
                    )
                fc_parts.append(f"{cur_v}[bv_{br_i}]overlay=0:0:enable='between(t,{b_start:.3f},{b_end:.3f})':eof_action=pass[vbroll_{br_i}]")
                cur_v = f"[vbroll_{br_i}]"

            if logo_path:
                l_idx = next_in_idx
                next_in_idx += 1
                cmd.extend(["-i", logo_path])
                fc_parts.append(f"[{l_idx}:v]scale='min(144,iw)':-2:flags=lanczos,format=rgba,colorchannelmixer=aa=0.88[wm]")
                fc_parts.append(f"{cur_v}[wm]overlay=main_w-overlay_w-26:28:format=auto[vlogo]")
                cur_v = "[vlogo]"

            if use_subtitles:
                fc_parts.append(f"{cur_v}subtitles='{escaped_ass}',fps=30[vout]")
            else:
                fc_parts.append(f"{cur_v}fps=30[vout]")

            if has_audio:
                fc_parts.append(
                    f"[acomp]dynaudnorm=f=150:g=15:p=0.9,afade=t=in:st=0:d=0.045,afade=t=out:st={fade_out_st:.3f}:d=0.10[aout]"
                )

            cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", "[vout]"])
            if has_audio:
                cmd.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
            else:
                cmd.append("-an")
            cmd.extend([*render_quality_args(), "-movflags", "+faststart", "-pix_fmt", "yuv420p", out])

        res = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
        if res.returncode != 0:
            raise Exception(f"{label} FFmpeg transcode failed: {res.stderr[-300:] if res.stderr else 'Unknown error'}")
        validate_rendered_mp4(out, max(0.5, min(total_dur, 1.0)))

    try:
        run_render(crop_filter, "Advanced", allow_complex=True)
    except Exception as primary_error:
        logger.warning(f"Advanced render failed; retrying basic fallback: {primary_error}")
        try:
            if os.path.exists(out):
                os.remove(out)
        except Exception:
            pass
        # If compaction/logo complex graph failed, keep subtitles synced safely on uncompacted fallback when needed
        fallback_crop = quality_frame_filter("(in_w-out_w)/2", aspect_ratio=aspect_ratio)
        if is_compacted and burn_captions and words:
            try:
                fb_words = translate_clip_words_preserve_timing(list(words), norm_lang) if norm_lang not in ("auto", "original") else list(words)
                generate_ass_file(fb_words, start, ass_path, end, style=caption_style, brand_accent=brand_accent)
                keep_segments[:] = [(start, end)]
            except Exception:
                pass
        run_render(fallback_crop, "Fallback", allow_complex=False)

    if os.path.exists(ass_path):
        try: os.remove(ass_path)
        except: pass

    # Prefer Cloudflare R2 (10GB free, $0 egress) when configured; otherwise Supabase for signed-in users or Modal volume.
    fname = os.path.basename(out)
    r2_url = upload_clip_to_r2(out, folder=user_id if user_id else "guest")
    if r2_url:
        return r2_url

    if user_id and access_token:
        public_url = upload_user_clip_to_supabase(out, user_id, access_token)
        if public_url:
            return public_url
        logger.warning("Signed-in clip could not be copied to Supabase Storage; serving Modal fallback URL.")

    if modal_volume:
        try:
            modal_volume.commit()
        except Exception as ve:
            logger.warning(f"Modal volume commit note after clip transcode: {ve}")
    return f"/clips/{fname}"


def _render_centered_fallback_clip(
    src: str,
    cut_start: float,
    cut_dur: float,
    out_path: str,
    words: Optional[List[dict]] = None,
    burn_captions: bool = True,
    caption_style: str = "neon",
    aspect_ratio: str = "9:16",
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    base: str = "",
    subtitle_language: str = "auto",
    brand_accent: Optional[str] = None,
) -> str:
    """Shared safe centered-crop FFmpeg fallback + cloud upload path with bounded timeout & temp cleanup."""
    ass_path = out_path + ".ass"
    try:
        basic_filter = quality_frame_filter("(in_w-out_w)/2", aspect_ratio=aspect_ratio)
        if burn_captions:
            if not words:
                raise Exception("Captions were requested, but no timestamped words were available.")
            norm_lang = normalize_subtitle_language(subtitle_language)
            fb_words = translate_clip_words_preserve_timing(list(words), norm_lang) if norm_lang not in ("auto", "original") else list(words)
            generate_ass_file(fb_words, cut_start, ass_path, cut_start + cut_dur, style=caption_style, brand_accent=brand_accent)
            escaped_ass = ass_path.replace("\\", "/").replace(":", "\\:")
            basic_filter += f",subtitles='{escaped_ass}'"
        basic_filter += ",fps=30"
        has_audio = True
        try:
            info = probe_source_media(src)
            has_audio = info.get("audio_streams", 0) > 0
        except Exception:
            has_audio = True
        audio_args = (
            ["-af", "asetpts=PTS-STARTPTS,dynaudnorm=f=150:g=15:p=0.9", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
            if has_audio
            else ["-an"]
        )
        cmd = [
            resolve_media_binary("FFMPEG_BINARY", "ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
            "-ss", str(max(0.0, cut_start)), "-i", src, "-t", str(max(1.0, cut_dur)),
            "-vf", basic_filter, *render_quality_args(),
            *audio_args, "-movflags", "+faststart", "-pix_fmt", "yuv420p", out_path,
        ]
        subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=420)
        validate_rendered_mp4(out_path, max(0.5, min(cut_dur, 1.0)))
    finally:
        if os.path.exists(ass_path):
            try:
                os.remove(ass_path)
            except OSError as cleanup_error:
                logger.warning(f"Could not remove subtitle temp file {ass_path}: {cleanup_error}")

    fname = os.path.basename(out_path)
    clip_url = upload_clip_to_r2(out_path, folder=user_id if user_id else "guest") or f"/clips/{fname}"
    if clip_url.startswith("/clips/") and user_id and access_token:
        pub = upload_user_clip_to_supabase(out_path, user_id, access_token)
        if pub:
            clip_url = pub
    if clip_url.startswith("/clips/") and base:
        clip_url = f"{base}{clip_url}"
    return clip_url

def modal_inference_analyze_chunks(chunks: List[Chunk], n: int) -> List[dict]:
    """Call our private Qwen3.6-35B Modal Inference Endpoint"""
    from openai import OpenAI
    client = OpenAI(
        base_url="https://ibeekay1993--clipz-qwen.modal.run/v1",
        api_key="unauthenticated-endpoint" # Unauthenticated endpoint allows this
    )
    payload_chunks = [{"id": idx, "start": round(c.start, 1), "end": round(c.end, 1), "duration": round(c.duration, 1), "text": c.text} for idx, c in enumerate(chunks)]
    prompt = f"""
You are an elite viral video editor for TikTok, Instagram Reels, and YouTube Shorts.
Analyze these transcript chunks and select EXACTLY {n} viral clips. YOU MUST RETURN EXACTLY {n} CLIPS.
Choose segments that have high-retention hooks, emotional spikes, or contrarian opinions.

TRANSCRIPT CHUNKS:
{json.dumps(payload_chunks, indent=2)}

Return ONLY JSON: {{"clips": [{{"chunk_id": int, "title": str, "viralScore": int, "hookType": str, "viralReason": str}}]}}
"""
    try:
        resp = client.chat.completions.create(
            model="Qwen/Qwen3.6-35B-A3B",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        content = resp.choices[0].message.content
        if "```json" in content:
             content = content.split("```json")[1].split("```")[0].strip()
        data = json.loads(content)
        return data.get("clips", [])
    except Exception as e:
        logger.error(f"Modal Qwen3.6 Inference Error: {e}")
        return []

def deepseek_analyze_chunks(chunks: List[Chunk], n: int) -> List[dict]:
    """DeepSeek-R1 Viral Reasoning AI via Free OpenRouter Inference"""
    payload_chunks = [{"id": idx, "start": round(c.start, 1), "end": round(c.end, 1), "text": c.text} for idx, c in enumerate(chunks)]
    prompt = f"""
You are an elite viral video editor for TikTok, Instagram Reels, and YouTube Shorts.
Analyze the transcript chunks below and select EXACTLY {n} viral clips. YOU MUST RETURN EXACTLY {n} CLIPS.
Choose segments that have high-retention hooks, emotional spikes, or contrarian opinions.

TRANSCRIPT CHUNKS:
{json.dumps(payload_chunks, indent=2)}

Return ONLY JSON: {{"clips": [{{"chunk_id": int, "title": str, "viralScore": int, "hookType": str, "viralReason": str}}]}}
"""
    try:
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Content-Type": "application/json"},
            json={"model": "deepseek/deepseek-r1:free", "messages": [{"role": "user", "content": prompt}]},
            timeout=10
        )
        if resp.status_code == 200:
            content = resp.json()['choices'][0]['message']['content']
            if "```json" in content:
                content = content.split("```json")[1].split("```")[0].strip()
            return json.loads(content).get("clips", [])
    except Exception as e:
        logger.warning(f"DeepSeek-R1 reasoning skipped: {e}")
    return []

def gemini_analyze_chunks(chunks: List[Chunk], n: int) -> List[dict]:
    """Fallback Multi-Modal Virality Analysis via Google Gemini 2.0 / 2.5 Flash API"""
    gemini_key = os.getenv("GEMINI_API_KEY")
    if not gemini_key:
        return []

    payload_chunks = []
    for idx, c in enumerate(chunks):
        payload_chunks.append({
            "id": idx, "start": round(c.start, 1), "end": round(c.end, 1), "duration": round(c.duration, 1), "text": c.text
        })

    prompt = f"""
You are an elite viral video editor for TikTok, Instagram Reels, and YouTube Shorts (like OpusClip).
Analyze the following transcript chunks from a video and select EXACTLY {n} of the most engaging, high-retention segments. YOU MUST RETURN EXACTLY {n} CLIPS, NO MORE, NO LESS.
Choose segments that have high-retention hooks, emotional spikes, or contrarian opinions.

TRANSCRIPT CHUNKS:
{json.dumps(payload_chunks, indent=2)}

Return ONLY a JSON object with key "clips". Each clip must have:
- "chunk_id": int (the id of the selected chunk)
- "title": str (catchy headline with emoji, max 6 words)
- "viralScore": int (82 to 99)
- "hookType": str (one of: Secret, Revelation, Story, Contrarian, Tutorial, Curiosity, Emotional, Warning)
- "viralReason": str (1 crisp sentence explaining why this clip will perform well)
- "brollQuery": str (A highly visual search query for a background image/video that perfectly matches the context of the speech. e.g. "falling money", "dark hacker room", "peaceful forest")
- "socialCaption": str (1-2 punchy sentences ready to post on TikTok/Reels/Shorts/X, no hashtags)
- "hashtags": list of 3-5 short lowercase hashtag strings without #
"""
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={gemini_key}"
        headers = {"Content-Type": "application/json"}
        data = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"response_mime_type": "application/json"}}
        resp = requests.post(url, headers=headers, json=data, timeout=12)
        if resp.status_code == 200:
            text_out = resp.json()['candidates'][0]['content']['parts'][0]['text']
            parsed = json.loads(text_out)
            return parsed.get("clips", [])
        else:
            logger.warning(f"Gemini Flash analysis status {resp.status_code}: {resp.text}")
            return []
    except Exception as e:
        logger.error(f"Gemini Flash analysis error: {e}")
        return []

_resolve_groq_chat_models = resolve_groq_chat_models

_EDITOR_SKILL_CACHE: Optional[str] = None
_DEFAULT_EDITOR_SKILL = (
    "You are a senior short-form retention video editor. Pick the strongest standalone moments evenly across "
    "the full video timeline (never favor the intro or filler), craft punchy 4-7 word titles, and output 1-2 "
    "specific spoken-word timed brollCues per clip when visual cutaways genuinely illustrate concrete nouns or actions."
)


def load_editor_skill_prompt() -> str:
    """Load Clipz's short-form editing & B-roll skill specification for LLM system prompts."""
    global _EDITOR_SKILL_CACHE
    if _EDITOR_SKILL_CACHE is not None:
        return _EDITOR_SKILL_CACHE
    here = os.path.dirname(os.path.abspath(__file__))
    for skill_path in (
        os.path.join(here, "editor_skill.md"),
        os.path.join(here, "backend", "editor_skill.md"),
        "/root/backend/editor_skill.md",
    ):
        try:
            if os.path.isfile(skill_path):
                with open(skill_path, "r", encoding="utf-8") as f:
                    text = f.read().strip()
                if text:
                    _EDITOR_SKILL_CACHE = text[:4500]
                    return _EDITOR_SKILL_CACHE
        except OSError:
            pass
    _EDITOR_SKILL_CACHE = _DEFAULT_EDITOR_SKILL
    return _EDITOR_SKILL_CACHE


def _prioritize_selector_models(models: List[str], prefer_flagship: bool = True) -> List[str]:
    if not models:
        return []
    if not prefer_flagship:
        fast_first = sorted(models, key=lambda m: (0 if ("8b" in m or "instant" in m or "scout" in m) else 1))
        return fast_first[:4]
    flagship_first = sorted(models, key=lambda m: (0 if ("llama-3.3-70b" in m or "70b" in m or "maverick" in m) else 1))
    return flagship_first[:4]


def _map_reduce_select_with_groq(client, chunks: List[Chunk], n: int, skill_prompt: str, fast_models: List[str], reduce_models: List[str]) -> List[dict]:
    """Full-timeline Map-Reduce AI selection so 1-3h podcasts evaluate start, middle, and end equally."""
    import math
    window_size = 24
    windows: List[List[Tuple[int, Chunk]]] = [
        [(i, chunks[i]) for i in range(s, min(len(chunks), s + window_size))]
        for s in range(0, len(chunks), window_size)
    ]
    per_win = max(3, min(6, int(math.ceil((max(n, 3) * 1.8) / max(1, len(windows)))) + 1))

    def _map_window(win_items: List[Tuple[int, Chunk]]) -> List[dict]:
        win_payload = [
            {"id": idx, "start": round(c.start, 1), "end": round(c.end, 1), "text": c.text[:380]}
            for idx, c in win_items
        ]
        map_prompt = (
            f"Scan ALL chunks in this section of a longer video and return the TOP {per_win} strongest standalone hooks.\n"
            f"Avoid intros, outros, and sponsor reads. Prioritize high-stakes stories, contrarian claims, actionable insights, and emotional turns.\n\n"
            f"CHUNKS:\n{json.dumps(win_payload)}\n\n"
            f'Return ONLY valid JSON: {{"candidates": [{{"chunk_id": int, "hookScore": int (70-99), "reason": "short 1-line hook summary"}}]}}'
        )
        for model_name in fast_models[:2]:
            try:
                resp = client.chat.completions.create(
                    model=model_name,
                    messages=[{"role": "system", "content": skill_prompt}, {"role": "user", "content": map_prompt}],
                    response_format={"type": "json_object"},
                    temperature=0.2,
                    max_tokens=900,
                )
                data = parse_json_object(resp.choices[0].message.content or "") or {}
                items = data.get("candidates") or data.get("clips") or []
                if isinstance(items, list) and items:
                    valid = []
                    for item in items:
                        try:
                            cid = int(item.get("chunk_id", -1))
                        except (TypeError, ValueError):
                            continue
                        if 0 <= cid < len(chunks):
                            valid.append({"chunk_id": cid, "hookScore": int(item.get("hookScore") or 82), "reason": str(item.get("reason") or "")})
                    if valid:
                        return valid
            except Exception as exc:
                logger.debug("Map window Groq error (%s): %s", model_name, exc)
        # Local heuristic guarantee if a window call fails
        local_scored = sorted(
            [(score(Chunk(c.start, c.end, c.text, c.words)).score, idx, c) for idx, c in win_items],
            key=lambda x: -x[0],
        )
        return [{"chunk_id": idx, "hookScore": sc, "reason": "; ".join(c.reasons[:1])} for sc, idx, c in local_scored[:per_win]]

    map_candidates: List[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(windows))) as pool:
        futs = [pool.submit(_map_window, w) for w in windows]
        for f in futs:
            try:
                map_candidates.extend(f.result(timeout=12))
            except Exception:
                pass

    # Keep top balanced finalists across timeline (up to 42 for concise high-precision Reduce)
    seen_ids = set()
    unique_cands = []
    for item in sorted(map_candidates, key=lambda x: -int(x.get("hookScore") or 0)):
        cid = int(item["chunk_id"])
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        unique_cands.append((cid, int(item.get("hookScore") or 80), str(item.get("reason") or "")))
    cap = min(42, max(n * 3, 24))
    shortlist = sorted(unique_cands[:cap], key=lambda item: item[0])
    if not shortlist:
        return []

    reduce_payload = [
        {
            "id": cid,
            "start": round(chunks[cid].start, 1),
            "end": round(chunks[cid].end, 1),
            "duration": round(chunks[cid].duration, 1),
            "hintScore": hscore,
            "hint": hint,
            "text": chunks[cid].text[:650],
        }
        for cid, hscore, hint in shortlist
    ]
    reduce_prompt = f"""
You scanned the ENTIRE long video across all time blocks and gathered these top candidate moments.
Select EXACTLY {n} distinct, non-overlapping clips that represent the absolute highest-retention highlights across the whole video.
Follow your editor skill rules: strong 0-3s hook, complete narrative payoff, even consideration of all acts, concrete spoken-word timed B-roll cues.

CANDIDATE MOMENTS:
{json.dumps(reduce_payload, indent=2)}

Return ONLY valid JSON:
{{"clips": [{{"chunk_id": int, "title": "crisp 4-7 word title", "viralScore": int (78-99), "hookType": "Secret|Revelation|Story|Contrarian|Tutorial|Curiosity|Emotional|Warning", "viralReason": "1 concise sentence explaining why this moment holds retention", "brollQuery": "2-4 word visual B-roll keyword matching what is spoken", "brollCues": [{{"offsetSec": float, "durationSec": float, "query": "2-4 word concrete visual scene"}}], "socialCaption": "1-2 punchy sentences ready to post, no hashtags", "hashtags": ["tag1", "tag2", "tag3"]}}]}}
"""
    for model_name in reduce_models:
        try:
            resp = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "system", "content": skill_prompt}, {"role": "user", "content": reduce_prompt}],
                response_format={"type": "json_object"},
                temperature=0.25,
                max_tokens=min(4096, 380 * max(n, 4)),
            )
            data = parse_json_object(resp.choices[0].message.content or "") or {}
            clips = data.get("clips", [])
            if clips:
                logger.info("Map-Reduce clip selector picked %d/%d clips using %s", len(clips), n, model_name)
                return clips
        except Exception as exc:
            logger.warning("Reduce Groq %s error: %s", model_name, exc)
    return []


def llama_analyze_chunks(chunks: List[Chunk], n: int) -> List[dict]:
    """Call Groq with the Clipz editor skill and Map-Reduce full-timeline analysis on 1-3h videos."""
    client = Groq(api_key=os.getenv("GROQ_API_KEY"))
    skill_prompt = load_editor_skill_prompt()
    all_models = _resolve_groq_chat_models(client)
    reduce_models = _prioritize_selector_models(all_models, prefer_flagship=True)
    fast_models = _prioritize_selector_models(all_models, prefer_flagship=False)

    if len(chunks) > 34:
        mr_clips = _map_reduce_select_with_groq(client, chunks, n, skill_prompt, fast_models, reduce_models)
        if mr_clips:
            return mr_clips

    indexed = list(enumerate(chunks))
    if len(indexed) > 40:
        scored_pairs = [(idx, score(Chunk(c.start, c.end, c.text, c.words)).score) for idx, c in indexed]
        top_ids = {idx for idx, _ in sorted(scored_pairs, key=lambda x: -x[1])[:40]}
        indexed = [(idx, c) for idx, c in indexed if idx in top_ids]

    payload_chunks = [
        {"id": idx, "start": round(c.start, 1), "end": round(c.end, 1), "duration": round(c.duration, 1), "text": c.text[:700]}
        for idx, c in indexed
    ]
    prompt = f"""
You are a senior short-form video editor selecting the best standalone clips for TikTok, Reels, and YouTube Shorts.
Select EXACTLY {n} distinct, non-overlapping clips from the transcript chunks below.
Prioritize:
1. Strong opening hook in the first 3 seconds (bold claim, question, story turn, or clear takeaway).
2. Complete, self-contained thought that makes sense without watching the rest of the video.
3. Avoid intros ("welcome back"), sponsor reads, and outros ("like and subscribe").

TRANSCRIPT CHUNKS:
{json.dumps(payload_chunks, indent=2)}

Return ONLY valid JSON:
{{"clips": [{{"chunk_id": int, "title": "crisp 4-7 word title", "viralScore": int (75-99), "hookType": "Secret|Revelation|Story|Contrarian|Tutorial|Curiosity|Emotional|Warning", "viralReason": "1 concise sentence explaining why this moment holds retention", "brollQuery": "2-4 word visual B-roll keyword matching what is talked about", "brollCues": [{{"offsetSec": float, "durationSec": float, "query": "2-4 word concrete visual scene"}}], "socialCaption": "1-2 punchy sentences ready to post, no hashtags", "hashtags": ["tag1", "tag2", "tag3"]}}]}}
"""
    for model_name in reduce_models:
        try:
            resp = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "system", "content": skill_prompt}, {"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
                temperature=0.25,
                max_tokens=min(4096, 380 * max(n, 4)),
            )
            data = parse_json_object(resp.choices[0].message.content or "") or {}
            clips = data.get("clips", [])
            if clips:
                logger.info(f"AI clip selector succeeded using Groq model: {model_name}")
                return clips
        except Exception as e:
            logger.warning(f"Groq {model_name} clip analysis error: {e}")
    return []

def run_ai_selector_with_timeout(label: str, fn, chunks: List[Chunk], n: int, timeout_sec: int) -> List[dict]:
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(fn, chunks, n)
    try:
        return future.result(timeout=timeout_sec) or []
    except concurrent.futures.TimeoutError:
        logger.warning(f"{label} clip analysis timed out after {timeout_sec}s; moving to the next selector.")
        return []
    except Exception as e:
        logger.warning(f"{label} clip analysis failed: {e}")
        return []
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

def orchestrate_multi_ai_pipeline(chunks: List[Chunk], n: int) -> List[dict]:
    """Fast-first AI clip selector: Groq Map-Reduce on long videos + Gemini/DeepSeek fallbacks."""
    clips = []
    if os.getenv("GROQ_API_KEY"):
        logger.info("Running Groq Llama-3 clip selector...")
        groq_timeout = 24 if len(chunks) > 34 else 12
        clips = run_ai_selector_with_timeout("Groq Llama-3", llama_analyze_chunks, chunks, n, groq_timeout)

    if not clips and os.getenv("GEMINI_API_KEY"):
        logger.info("Delegating to Google Gemini Flash...")
        clips = run_ai_selector_with_timeout("Gemini Flash", gemini_analyze_chunks, chunks, n, 10)

    if not clips and os.getenv("OPENROUTER_API_KEY"):
        logger.info("Delegating to DeepSeek-R1...")
        clips = run_ai_selector_with_timeout("DeepSeek-R1", deepseek_analyze_chunks, chunks, n, 10)

    return clips or []

# Persistent Job Tracking
JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_TOKENS = {}
modal_background_job_fn = None
modal_render_worker_fn = None
modal_volume = None


def execute_single_render_worker_spec(spec: dict) -> dict:
    """Execute one clip render inside an isolated 4-vCPU Modal container (or local thread fallback)."""
    idx = int(spec["index"])
    try:
        clip_url = transcode_and_upload(
            spec["src"],
            float(spec["start"]),
            float(spec["end"]),
            spec["out"],
            words=spec.get("words") or [],
            burn_captions=bool(spec.get("burn_captions")),
            caption_style=str(spec.get("caption_style") or "neon"),
            user_id=spec.get("user_id"),
            access_token=spec.get("access_token"),
            aspect_ratio=str(spec.get("aspect_ratio") or "9:16"),
            tracking_mode=str(spec.get("tracking_mode") or "smart"),
            source_info=spec.get("source_info"),
            ffmpeg_threads=int(spec.get("ffmpeg_threads") or 4),
            trim_mode=str(spec.get("trim_mode") or "natural"),
            subtitle_language=str(spec.get("subtitle_language") or "auto"),
            brand_logo_id=str(spec.get("brand_logo_id") or ""),
            brand_accent=str(spec.get("brand_accent") or ""),
            motion_effect=str(spec.get("motion_effect") or "kinetics"),
            broll_mode=str(spec.get("broll_mode") or "off"),
            broll_query=str(spec.get("broll_query") or ""),
            broll_topic=str(spec.get("broll_topic") or ""),
            broll_id=str(spec.get("broll_id") or ""),
            hook_title=str(spec.get("hook_title") or ""),
            broll_cues=spec.get("broll_cues"),
        )
        base = str(spec.get("base") or "").rstrip("/")
        if clip_url.startswith("/clips/") and base:
            clip_url = f"{base}{clip_url}"
        return {"index": idx, "ok": True, "clip_url": clip_url}
    except Exception as exc:
        logger.error("Clip worker %s failed: %s", idx, exc)
        return {"index": idx, "ok": False, "error": str(exc)}


def dispatch_clip_renders_parallel(specs: List[dict], progress_cb=None) -> Dict[int, dict]:
    """Fan out multi-clip renders across Modal 4-vCPU containers when available; fallback to local ThreadPoolExecutor."""
    results: Dict[int, dict] = {}
    if not specs:
        return results

    storage_root_abs = os.path.abspath(STORAGE_DIR)
    can_modal_fanout = (
        modal_render_worker_fn is not None
        and len(specs) >= 2
        and os.getenv("MODAL_IS_REMOTE") == "1"
        and all(os.path.abspath(str(s.get("src") or "")).startswith(storage_root_abs + os.sep) for s in specs)
    )
    if can_modal_fanout:
        try:
            if modal_volume:
                try:
                    modal_volume.commit()
                except Exception:
                    pass
            worker_specs = [{**s, "ffmpeg_threads": 4} for s in specs]
            done_n = 0
            for item in modal_render_worker_fn.map(worker_specs, order_outputs=False, return_exceptions=True):
                done_n += 1
                if isinstance(item, dict) and "index" in item:
                    results[int(item["index"])] = item
                if progress_cb:
                    try:
                        progress_cb(done_n, len(worker_specs), item if isinstance(item, dict) else {})
                    except Exception:
                        pass
            if results:
                return results
        except Exception as exc:
            logger.warning("Modal parallel worker fan-out fell back cleanly to local threads: %s", exc)
            results.clear()

    workers_n = render_worker_count(len(specs))
    local_threads = ffmpeg_threads_for_workers(workers_n)
    local_specs = [{**s, "ffmpeg_threads": local_threads} for s in specs]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers_n) as executor:
        futs = [executor.submit(execute_single_render_worker_spec, s) for s in local_specs]
        done_n = 0
        for fut in concurrent.futures.as_completed(futs):
            done_n += 1
            res = fut.result()
            results[int(res["index"])] = res
            if progress_cb:
                try:
                    progress_cb(done_n, len(local_specs), res)
                except Exception:
                    pass
    return results

STORAGE_DIR = _STORAGE_ROOT if _STORAGE_ROOT else ("/root/storage" if os.path.exists("/root/storage") or os.path.exists("/root") else tempfile.gettempdir())
JOBS_FILE = os.path.join(STORAGE_DIR, "jobs_state.json")

def _prune_jobs_locked(max_entries: int = 80):
    if len(JOBS) <= max_entries:
        return
    ordered = sorted(
        JOBS.items(),
        key=lambda kv: float(kv[1].get("_updated_at") or kv[1].get("expires_at") or 0),
        reverse=True,
    )
    JOBS.clear()
    JOBS.update(ordered[:max_entries])

def _save_jobs_to_disk(commit_volume: bool = False):
    try:
        os.makedirs(STORAGE_DIR, exist_ok=True)
        with JOBS_LOCK:
            _prune_jobs_locked()
            snapshot = json.dumps(JOBS)
        tmp_path = JOBS_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(snapshot)
        os.replace(tmp_path, JOBS_FILE)
        if commit_volume and modal_volume:
            try:
                modal_volume.commit()
            except Exception as ve:
                logger.warning(f"Modal volume commit note: {ve}")
    except Exception as e:
        logger.warning(f"Could not persist jobs to disk: {e}")

def _load_jobs_from_disk(force_reload: bool = False):
    global JOBS
    # Only reload the Modal Volume when explicitly asked (e.g., job_id missing from memory).
    # Calling volume.reload() on every status poll races with active /api/upload and ffmpeg writes
    # and can wipe uncommitted files inside /root/storage mid-job.
    if force_reload and modal_volume:
        try:
            modal_volume.reload()
        except Exception:
            pass
    if os.path.exists(JOBS_FILE):
        try:
            with open(JOBS_FILE, "r", encoding="utf-8") as f:
                disk_jobs = json.load(f)
            with JOBS_LOCK:
                for jid, rec in disk_jobs.items():
                    if not isinstance(rec, dict):
                        continue
                    cur = JOBS.get(jid)
                    if not cur:
                        JOBS[jid] = rec
                    else:
                        cur_prog = int(cur.get("progress") or 0)
                        disk_prog = int(rec.get("progress") or 0)
                        if rec.get("status") in ("completed", "failed") or (cur.get("status") == "processing" and disk_prog > cur_prog):
                            JOBS[jid] = rec
        except Exception as e:
            logger.warning(f"Could not load jobs from disk: {e}")

def _supabase_service_key() -> str:
    return (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()


def _supabase_rest_headers(access_token: Optional[str] = None) -> Dict[str, str]:
    bearer = _supabase_service_key() or (access_token or "").strip() or (SUPABASE_KEY or "")
    return {
        "apikey": SUPABASE_KEY or bearer,
        "Authorization": f"Bearer {bearer}",
        "Content-Type": "application/json",
    }


def persist_job_to_supabase(data: dict, access_token: Optional[str] = None) -> None:
    svc = _supabase_service_key()
    if not (SUPABASE_URL and SUPABASE_KEY and (access_token or svc)):
        return
    headers = {**_supabase_rest_headers(access_token), "Prefer": "resolution=merge-duplicates"}
    res = requests.post(
        f"{SUPABASE_URL.rstrip('/')}/rest/v1/jobs",
        headers=headers,
        json=data,
        timeout=12,
    )
    if res.status_code >= 400:
        raise Exception(f"{res.status_code}: {res.text[:300]}")


def fetch_job_from_supabase(job_id: str, caller_token: Optional[str] = None) -> Optional[dict]:
    """Fetch a durable job record from Supabase Postgres across distributed Modal containers."""
    svc = _supabase_service_key()
    if not (SUPABASE_URL and SUPABASE_KEY and (caller_token or svc)):
        return None
    try:
        res = requests.get(
            f"{SUPABASE_URL.rstrip('/')}/rest/v1/jobs",
            headers=_supabase_rest_headers(caller_token),
            params={"job_id": f"eq.{job_id}", "select": "*", "limit": "1"},
            timeout=10,
        )
        if res.status_code == 200:
            rows = res.json()
            if isinstance(rows, list) and rows:
                return rows[0]
    except Exception as e:
        logger.warning(f"Failed to fetch job status from Supabase DB ({job_id}): {e}")
    return None

def push_job_update(job_id: str, progress: int, current_step: str, status: str = None, result: dict = None, error: str = None, user_id: str = None, access_token: str = None):
    if not JOBS and os.path.exists(JOBS_FILE):
        _load_jobs_from_disk()
    with JOBS_LOCK:
        existing_rec = JOBS.get(job_id, {}) if job_id else {}
        existing_user_id = existing_rec.get("user_id")
        existing_prog = int(existing_rec.get("progress") or 0)
        existing_status = existing_rec.get("status")
        effective_user_id = user_id or existing_user_id
        if job_id and access_token:
            JOB_TOKENS[job_id] = access_token
        effective_token = access_token or JOB_TOKENS.get(job_id)

        # Keep progress strictly monotonic while a job is processing so UI bars never jump backwards.
        effective_status = status or existing_status or "processing"
        safe_progress = max(0, min(100, int(progress or 0)))
        if effective_status == "processing":
            safe_progress = max(safe_progress, existing_prog)

        data = {
            "job_id": job_id,
            "progress": safe_progress,
            "current_step": current_step,
            "_updated_at": time.time(),
        }
        if status: data["status"] = status
        if result: data["result"] = result
        if error: data["error"] = error
        if effective_user_id:
            data["user_id"] = effective_user_id
            data["retention_policy"] = "account_saved"
            data["expires_at"] = None
        else:
            data["retention_policy"] = "anonymous_24h"
            data["expires_at"] = int(time.time() + 86400)

        if job_id:
            if job_id not in JOBS:
                JOBS[job_id] = {"job_id": job_id, "status": "processing", "progress": 0, "current_step": "", "result": None, "error": None}
            JOBS[job_id].update(data)

    should_commit = bool(status in ("completed", "failed") or safe_progress <= 5)
    _save_jobs_to_disk(commit_volume=should_commit)

    should_sync_supa = bool(
        job_id
        and ((effective_user_id and effective_token) or _supabase_service_key())
        and (status in ("completed", "failed") or safe_progress <= 5 or (safe_progress - existing_prog) >= 12)
    )
    if should_sync_supa:
        try:
            from datetime import datetime, timezone
            supabase_row = {k: v for k, v in data.items() if k != "_updated_at"}
            supabase_row["updated_at"] = datetime.now(timezone.utc).isoformat()
            persist_job_to_supabase(supabase_row, effective_token)
        except Exception as e:
            logger.warning(f"Failed to persist job status in Supabase Postgres ({job_id}): {e}")

_STOPWORDS_FOR_TAGS = {
    "about", "after", "again", "against", "because", "before", "being", "between",
    "could", "during", "every", "first", "found", "going", "great", "having",
    "heres", "inside", "might", "never", "other", "people", "really", "right",
    "should", "since", "still", "their", "there", "these", "thing", "things",
    "think", "those", "through", "today", "under", "using", "wanted", "where",
    "which", "while", "without", "would", "years", "youre", "clipz",
}


def build_social_caption_and_hashtags(title_text: str, chunk: Chunk) -> Tuple[str, List[str]]:
    """Return ready-to-post social caption & normalized hashtags (AutoClip-inspired, zero extra LLM calls)."""
    raw_tags = getattr(chunk, "hashtags", None) or []
    clean_tags: List[str] = []
    for t in raw_tags:
        tag = re.sub(r"[^a-zA-Z0-9_]", "", str(t or "")).lower().lstrip("#")
        if 2 <= len(tag) <= 24 and tag not in clean_tags:
            clean_tags.append(tag)
        if len(clean_tags) >= 5:
            break

    if not clean_tags:
        hook_tag = re.sub(r"[^a-zA-Z0-9]", "", str(chunk.hook or "")).lower()
        if hook_tag and hook_tag not in ("general",):
            clean_tags.append(hook_tag)
        candidates = re.findall(r"[a-zA-Z]{5,}", f"{title_text} {chunk.text[:240]}")
        for word in candidates:
            lw = word.lower()
            if lw in _STOPWORDS_FOR_TAGS or lw in clean_tags:
                continue
            clean_tags.append(lw)
            if len(clean_tags) >= 4:
                break
        if "shorts" not in clean_tags and len(clean_tags) < 5:
            clean_tags.append("shorts")

    caption = str(getattr(chunk, "social_caption", "") or "").strip()
    if not caption:
        reason = (chunk.reasons[0] if chunk.reasons else "").strip().rstrip(".")
        clean_title = str(title_text or "").strip().rstrip(".")
        if clean_title and reason and reason.lower() != "high-engagement clip":
            caption = f"{clean_title}. {reason}."
        elif clean_title:
            caption = f"{clean_title}."
        else:
            caption = " ".join(w["word"] for w in chunk.words[:24]).strip()
    return caption[:400], [f"#{t}" for t in clean_tags]


def run_pipeline(vpath: str, url_or_name: str, n: int, base: str, job_id: str = None, burn_captions: bool = True, user_id: str = None, access_token: str = None, clip_duration: str = "auto", caption_style: str = "neon", aspect_ratio: str = "9:16", tracking_mode: str = "smart", trim_mode: str = "natural", subtitle_language: str = "auto", brand_logo_id: str = "", brand_accent: str = "", motion_effect: str = "kinetics", broll_mode: str = "off", broll_topic: str = "", broll_id: str = "") -> dict:
    def update_job(prog: int, step: str):
        if job_id:
            push_job_update(job_id, prog, step, user_id=user_id, access_token=access_token)

    update_job(12, "Extracting audio & transcribing speech...")
    logger.info("Starting Multi-AI Engine transcript analysis...")
    words = []

    if is_youtube_url(url_or_name):
        words = fetch_youtube_transcript_words(url_or_name)
        if words:
            logger.info(f"YouTube transcript fast-track fetched {len(words)} timestamped words.")
            update_job(40, "Transcript loaded from captions.")

    if not words:
        try:
            words = transcribe(vpath, progress_cb=update_job)
        except Exception as te:
            logger.exception(f"Speech transcription failed for {url_or_name}: {te}")
            raise RuntimeError(
                "Speech transcription failed. Check that GROQ_API_KEY is configured in the Modal "
                "clipz-secrets secret and that the video contains a clear audio track, then try again."
            ) from te

    update_job(44, "Analyzing transcript for best viral moments...")
    min_sec, target_sec, max_sec = parse_duration_target(clip_duration)
    chunks = semantic_chunks(words, min_sec=min_sec, max_sec=max_sec)
    if not chunks and words:
        # Short video with real spoken words: create a single real-word chunk instead of failing.
        first_s = max(0.0, words[0]["startMs"] / 1000.0)
        last_e = max(first_s + 1.5, words[-1]["endMs"] / 1000.0)
        chunks = [Chunk(start=first_s, end=last_e, text=" ".join(w["word"] for w in words), words=list(words), score=80, viable=True)]
    if not chunks:
        raise RuntimeError("Speech was transcribed, but no suitable clip segments could be formed.")

    # Call Orchestrated Multi-AI Microservices Pipeline
    try:
        ai_analysis = orchestrate_multi_ai_pipeline(chunks, n)
    except Exception as ae:
        logger.warning(f"AI clip analysis unavailable, using heuristic chunk scores: {ae}")
        ai_analysis = []
    chosen_chunks = []
    if ai_analysis:
        seen_cids = set()
        for la in ai_analysis:
            try:
                cid = int(la.get("chunk_id", -1))
            except (TypeError, ValueError):
                continue
            if 0 <= cid < len(chunks) and cid not in seen_cids:
                seen_cids.add(cid)
                c = chunks[cid]
                c.score = int(la.get("viralScore") or 85)
                c.hook = str(la.get("hookType") or "General")
                c.reasons = [str(la.get("viralReason") or "High-engagement viral hook")]
                c.broll_query = str(la.get("brollQuery") or "")
                c.broll_cues = la.get("brollCues") if isinstance(la.get("brollCues"), list) else []
                c.social_caption = str(la.get("socialCaption") or "").strip()
                raw_ht = la.get("hashtags")
                c.hashtags = [str(x).strip() for x in raw_ht] if isinstance(raw_ht, list) else []
                chosen_title = str(la.get("title") or c.title()).strip() or c.title()
                chosen_chunks.append((c, chosen_title))

    if len(chosen_chunks) < n:
        scored = [score(c, min_sec=min_sec, max_sec=max_sec) for c in chunks]
        heuristic_chosen = [(c, c.title()) for c in select(scored, n)]
        for hc, htitle in heuristic_chosen:
            if len(chosen_chunks) >= n:
                break
            if not any(max(cc[0].start, hc.start) < min(cc[0].end, hc.end) for cc in chosen_chunks):
                chosen_chunks.append((hc, htitle))

    chosen_chunks = fill_requested_chunks(chosen_chunks, n, candidates=chunks)

    update_job(55, "Rendering downloadable MP4 clips...")
    clips_out = [None] * len(chosen_chunks)
    clip_errors = []
    source_meta_cached = None
    try:
        source_meta_cached = probe_source_media(vpath)
    except Exception:
        source_meta_cached = None

    specs = []
    prepared_meta = {}
    for i, (chunk, title_text) in enumerate(chosen_chunks):
        fname = f"clip_{uuid.uuid4().hex[:8]}_{i}.mp4"
        fpath = os.path.join(CLIPS_DIR, fname)
        captions = response_captions_for_chunk(chunk)
        social_caption, hashtags = build_social_caption_and_hashtags(title_text, chunk)
        prepared_meta[i] = {
            "id": i,
            "title": title_text,
            "startSec": int(chunk.start),
            "endSec": int(chunk.end),
            "viralScore": chunk.score or 85,
            "viralReason": chunk.reasons[0] if chunk.reasons else "High-engagement clip",
            "captions": captions,
            "socialCaption": social_caption,
            "hashtags": hashtags,
            "hookType": chunk.hook,
            "durationSec": round(chunk.duration, 1),
            "brollQuery": getattr(chunk, "broll_query", ""),
            "brollCues": getattr(chunk, "broll_cues", []),
        }
        specs.append({
            "index": i,
            "src": vpath,
            "start": float(chunk.start),
            "end": float(chunk.end),
            "out": fpath,
            "words": chunk.words,
            "burn_captions": burn_captions,
            "caption_style": caption_style,
            "user_id": user_id,
            "access_token": access_token,
            "aspect_ratio": aspect_ratio,
            "tracking_mode": tracking_mode,
            "source_info": source_meta_cached,
            "trim_mode": trim_mode,
            "subtitle_language": subtitle_language,
            "brand_logo_id": brand_logo_id,
            "brand_accent": brand_accent,
            "motion_effect": motion_effect,
            "broll_mode": broll_mode,
            "broll_query": getattr(chunk, "broll_query", "") or title_text,
            "broll_cues": getattr(chunk, "broll_cues", []),
            "broll_topic": broll_topic,
            "broll_id": broll_id,
            "hook_title": title_text,
            "base": base,
        })

    total_chunks = max(1, len(specs))

    def _on_clip_done(done_n: int, tot_n: int, _res: dict):
        update_job(58 + int((done_n / max(1, tot_n)) * 36), f"Rendered clip {done_n} of {tot_n}...")

    render_results = dispatch_clip_renders_parallel(specs, progress_cb=_on_clip_done)
    for i in range(len(chosen_chunks)):
        rr = render_results.get(i)
        if rr and rr.get("ok") and rr.get("clip_url"):
            item = dict(prepared_meta[i])
            item["clipUrl"] = rr["clip_url"]
            item["clip_url"] = rr["clip_url"]
            clips_out[i] = item
        else:
            clip_errors.append(f"Clip {i + 1}: {(rr or {}).get('error') or 'render error'}")

    # Retry any failed clips once with the shared centered-crop safe fallback
    for idx in range(len(clips_out)):
        if clips_out[idx] is None and idx < len(chosen_chunks):
            chunk, title_text = chosen_chunks[idx]
            fname = f"clip_{uuid.uuid4().hex[:8]}_{idx}_retry.mp4"
            fpath = os.path.join(CLIPS_DIR, fname)
            try:
                logger.info(f"Retrying clip {idx + 1} with basic centered crop...")
                clip_url = _render_centered_fallback_clip(
                    vpath, chunk.start, chunk.duration, fpath,
                    words=chunk.words, burn_captions=burn_captions, caption_style=caption_style,
                    aspect_ratio=aspect_ratio, user_id=user_id, access_token=access_token, base=base,
                    subtitle_language=subtitle_language, brand_accent=brand_accent,
                )
                captions = response_captions_for_chunk(chunk)
                social_caption, hashtags = build_social_caption_and_hashtags(title_text, chunk)
                clips_out[idx] = {
                    "id": idx, "title": title_text,
                    "startSec": int(chunk.start), "endSec": int(chunk.end),
                    "viralScore": chunk.score or 80,
                    "viralReason": chunk.reasons[0] if chunk.reasons else "High-engagement clip",
                    "captions": captions,
                    "socialCaption": social_caption,
                    "hashtags": hashtags,
                    "hookType": chunk.hook,
                    "durationSec": round(chunk.duration, 1),
                    "clipUrl": clip_url, "clip_url": clip_url,
                    "brollQuery": getattr(chunk, "broll_query", ""),
                }
                logger.info(f"Retry render succeeded for clip {idx + 1}")
            except Exception as retry_err:
                logger.error(f"Retry render also failed for clip {idx + 1}: {retry_err}")

    clips_out = [c for c in clips_out if c is not None]
    if not clips_out:
        detail = "; ".join(clip_errors) if clip_errors else "all clips failed during transcoding"
        raise Exception(f"No clips could be rendered into MP4 output. {detail}")

    if modal_volume:
        try:
            modal_volume.commit()
            logger.info("Committed modal_volume after all clips transcoded in run_pipeline.")
        except Exception as ve:
            logger.warning(f"Modal volume commit note in run_pipeline: {ve}")

    result = {"url": url_or_name, "duration": words[-1]["endMs"]/1000 if words else get_duration(vpath), "clips": clips_out, "status": "completed"}
    logger.info(f"Pipeline completed successfully. Rendered {len(clips_out)} clips.")
    update_job(100, "Complete")
    return result

def run_youtube_transcript_first_pipeline(url: str, n: int, base: str, job_id: str = None, user_id: str = None, access_token: str = None, clip_duration: str = "auto") -> dict:
    """Fast path for captioned YouTube videos: score captions first, then download only selected windows."""
    def update_job(prog: int, step: str):
        if job_id:
            push_job_update(job_id, prog, step, user_id=user_id, access_token=access_token)

    update_job(8, "Fetching YouTube captions before downloading media...")
    words = fetch_youtube_transcript_words(url)
    if not words:
        raise Exception("No YouTube captions were available for transcript-first processing.")

    min_sec, target_sec, max_sec = parse_duration_target(clip_duration)
    chunks = semantic_chunks(words, min_sec=min_sec, max_sec=max_sec)
    if not chunks:
        duration = max(30.0, words[-1]["endMs"] / 1000.0)
        chunks = []
        clip_count = max(1, min(n, 30))
        clip_len = min(max_sec, max(min_sec, target_sec))
        for i in range(clip_count):
            start = i * clip_len
            end = min(start + clip_len, duration)
            clip_words = [w for w in words if start <= (w.get("startMs", 0) / 1000.0) <= end]
            if not clip_words:
                continue
            text = " ".join(w["word"] for w in clip_words)
            chunks.append(Chunk(start=start, end=end, text=text, words=clip_words, score=80, viable=True))
    if not chunks:
        raise Exception("Could not form caption-based clip segments.")

    update_job(18, "Scoring caption segments for viral moments...")
    try:
        ai_analysis = orchestrate_multi_ai_pipeline(chunks, n)
    except Exception as ae:
        logger.warning(f"Caption-first AI clip analysis unavailable, using heuristic scoring: {ae}")
        ai_analysis = []

    chosen_chunks = []
    if ai_analysis:
        for la in ai_analysis:
            cid = la.get("chunk_id", 0)
            if 0 <= cid < len(chunks):
                c = chunks[cid]
                c.score = la.get("viralScore", 85)
                c.hook = la.get("hookType", "General")
                c.reasons = [la.get("viralReason", "High-engagement viral hook")]
                c.broll_query = la.get("brollQuery", "")
                chosen_chunks.append((c, la.get("title", c.title())))

    if len(chosen_chunks) < n:
        scored = [score(c, min_sec=min_sec, max_sec=max_sec) for c in chunks]
        heuristic_chosen = [(c, c.title()) for c in select(scored, n)]
        for hc, htitle in heuristic_chosen:
            if len(chosen_chunks) >= n:
                break
            if not any(cc[0].text == hc.text for cc in chosen_chunks):
                chosen_chunks.append((hc, htitle))

    chosen_chunks = fill_requested_chunks(chosen_chunks, n, candidates=chunks)

    if not chosen_chunks:
        raise Exception("No viable caption segments selected.")

    clips_out = [None] * len(chosen_chunks)

    def process_youtube_clip(i, chunk, title_text):
        section_start = max(0.0, chunk.start - 2.0)
        section_end = chunk.end + 2.0
        section_path = download_youtube_section(url, RAW_UPLOADS_DIR, section_start, section_end, i, job_id)

        adjusted_words = []
        for w in chunk.words:
            adjusted_words.append({
                "word": w["word"],
                "startMs": max(0, int(w["startMs"] - (section_start * 1000))),
                "endMs": max(80, int(w["endMs"] - (section_start * 1000))),
            })

    update_job(50, "Analysis Complete. Awaiting User Edits...")
    clips_out = []
    for i, (chunk, title_text) in enumerate(chosen_chunks):
        captions = response_captions_for_chunk(chunk)
        clips_out.append({
            "id": i,
            "title": title_text,
            "startSec": round(chunk.start, 2),
            "endSec": round(chunk.end, 2),
            "viralScore": chunk.score or 85,
            "viralReason": chunk.reasons[0] if chunk.reasons else "High-engagement caption segment",
            "captions": captions,
            "hookType": chunk.hook,
            "durationSec": round(chunk.duration, 1),
            "vpath": url # Since it's a URL, we pass the URL so the render job knows to download the section
        })

    clips_out = [c for c in clips_out if c is not None]

    return {"url": url, "duration": words[-1]["endMs"] / 1000.0 if words else 0, "clips": clips_out, "status": "needs_review"}


def execute_url_job_bg(job_id: str, url: str, n: int, base: str, user_id: str = None, access_token: str = None, burn_captions: bool = True, clip_duration: str = "auto", caption_style: str = "neon", aspect_ratio: str = "9:16", tracking_mode: str = "smart", live_duration_sec: int = 120, start_sec: Optional[float] = None, end_sec: Optional[float] = None, trim_mode: str = "natural", subtitle_language: str = "auto", brand_logo_id: str = "", brand_accent: str = "", motion_effect: str = "kinetics", broll_mode: str = "off", broll_topic: str = "", broll_id: str = ""):
    try:
        if is_youtube_url(url) and start_sec is None and end_sec is None:
            try:
                res = run_youtube_transcript_first_pipeline(url, n, base, job_id, user_id=user_id, access_token=access_token, clip_duration=clip_duration)
                res["aspect_ratio"] = aspect_ratio
                res["tracking_mode"] = tracking_mode
                res["trim_mode"] = trim_mode
                res["subtitle_language"] = subtitle_language
                res["brand_logo_id"] = brand_logo_id
                res["brand_accent"] = brand_accent
                res["motion_effect"] = motion_effect
                res["broll_mode"] = broll_mode
                res["broll_topic"] = broll_topic
                res["broll_id"] = broll_id
                push_job_update(job_id, progress=100, current_step="Complete", status="completed", result=res, user_id=user_id, access_token=access_token)
                return
            except Exception as fast_err:
                logger.warning(f"Transcript-first YouTube pipeline failed; switching to fast audio-only transcription: {fast_err}")
                push_job_update(job_id, progress=10, current_step="Fetching audio track for fast AI analysis...", user_id=user_id, access_token=access_token)

            # Audio-first fast path: download tiny audio (~3-5s) -> Groq Whisper -> select clips -> render ONLY selected windows!
            try:
                audio_path = download_audio_only_ingest(url, RAW_UPLOADS_DIR, job_id)
                push_job_update(job_id, progress=24, current_step="Transcribing speech with Groq Whisper...", user_id=user_id, access_token=access_token)
                words = transcribe(audio_path)
                try:
                    os.remove(audio_path)
                except OSError:
                    pass
                min_sec, target_sec, max_sec = parse_duration_target(clip_duration)
                chunks = semantic_chunks(words, min_sec=min_sec, max_sec=max_sec)
                if not chunks and words:
                    first_s = max(0.0, words[0]["startMs"] / 1000.0)
                    last_e = max(first_s + 1.5, words[-1]["endMs"] / 1000.0)
                    chunks = [Chunk(start=first_s, end=last_e, text=" ".join(w["word"] for w in words), words=list(words), score=80, viable=True)]
                if not chunks:
                    raise RuntimeError("No viable clip segments found in audio.")
                push_job_update(job_id, progress=40, current_step="Selecting best viral moments...", user_id=user_id, access_token=access_token)
                ai_analysis = orchestrate_multi_ai_pipeline(chunks, n)
                chosen_chunks = []
                for la in ai_analysis:
                    cid = la.get("chunk_id", 0)
                    if 0 <= cid < len(chunks):
                        c = chunks[cid]
                        c.score = la.get("viralScore", 85)
                        c.hook = la.get("hookType", "General")
                        c.reasons = [la.get("viralReason", "High-engagement hook")]
                        chosen_chunks.append((c, la.get("title", c.title())))
                if len(chosen_chunks) < n:
                    scored = [score(c, min_sec=min_sec, max_sec=max_sec) for c in chunks]
                    for hc in select(scored, n):
                        if len(chosen_chunks) >= n:
                            break
                        if not any(cc[0].text == hc.text for cc in chosen_chunks):
                            chosen_chunks.append((hc, hc.title()))
                chosen_chunks = fill_requested_chunks(chosen_chunks, n, candidates=chunks)
                clips_out = [
                    {
                        "id": i,
                        "title": title_text,
                        "startSec": round(chunk.start, 2),
                        "endSec": round(chunk.end, 2),
                        "viralScore": chunk.score or 85,
                        "viralReason": chunk.reasons[0] if chunk.reasons else "High-engagement clip",
                        "captions": response_captions_for_chunk(chunk),
                        "hookType": chunk.hook,
                        "durationSec": round(chunk.duration, 1),
                        "vpath": url,
                    }
                    for i, (chunk, title_text) in enumerate(chosen_chunks)
                ]
                res = {
                    "url": url,
                    "duration": words[-1]["endMs"] / 1000.0 if words else 0,
                    "clips": clips_out,
                    "status": "needs_review",
                    "aspect_ratio": aspect_ratio,
                    "tracking_mode": tracking_mode,
                    "trim_mode": trim_mode,
                    "subtitle_language": subtitle_language,
                    "brand_logo_id": brand_logo_id,
                    "brand_accent": brand_accent,
                    "motion_effect": motion_effect,
                    "broll_mode": broll_mode,
                    "broll_topic": broll_topic,
                    "broll_id": broll_id,
                }
                push_job_update(job_id, progress=100, current_step="Complete", status="completed", result=res, user_id=user_id, access_token=access_token)
                return
            except Exception as audio_err:
                logger.warning(f"Audio-first fast path failed ({audio_err}); falling back to full yt-dlp video ingest...")
                push_job_update(job_id, progress=15, current_step="Downloading video stream for clipping...", user_id=user_id, access_token=access_token)
                vpath = download_video_ingest(url, RAW_UPLOADS_DIR, job_id, live_duration_sec=live_duration_sec, start_sec=start_sec, end_sec=end_sec)
                execute_job_bg(job_id, vpath, url, n, base, user_id=user_id, access_token=access_token, burn_captions=burn_captions, clip_duration=clip_duration, caption_style=caption_style, aspect_ratio=aspect_ratio, tracking_mode=tracking_mode, trim_mode=trim_mode, subtitle_language=subtitle_language, brand_logo_id=brand_logo_id, brand_accent=brand_accent, motion_effect=motion_effect, broll_mode=broll_mode, broll_topic=broll_topic, broll_id=broll_id)
                return

        vpath = download_video_ingest(url, RAW_UPLOADS_DIR, job_id, live_duration_sec=live_duration_sec, start_sec=start_sec, end_sec=end_sec)
        execute_job_bg(job_id, vpath, url, n, base, user_id=user_id, access_token=access_token, burn_captions=burn_captions, clip_duration=clip_duration, caption_style=caption_style, aspect_ratio=aspect_ratio, tracking_mode=tracking_mode, trim_mode=trim_mode, subtitle_language=subtitle_language, brand_logo_id=brand_logo_id, brand_accent=brand_accent, motion_effect=motion_effect, broll_mode=broll_mode, broll_topic=broll_topic, broll_id=broll_id)
    except Exception as e:
        logger.error(f"URL job {job_id} failed: {e}")
        push_job_update(job_id, progress=0, current_step="Failed", status="failed", error=str(e), user_id=user_id, access_token=access_token)

def execute_render_job_bg(job_id: str, url: str, clips: List[dict], base: str, user_id: str = None, access_token: str = None, burn_captions: bool = True, caption_style: str = "neon", aspect_ratio: str = "9:16", tracking_mode: str = "smart", trim_mode: str = "natural", subtitle_language: str = "auto", brand_logo_id: str = "", brand_accent: str = "", motion_effect: str = "kinetics", broll_mode: str = "off", broll_topic: str = "", broll_id: str = ""):
    full_video_cache = {"path": None, "lock": threading.Lock()}
    downloaded_sections: List[str] = []
    try:
        is_yt = is_youtube_url(url)
        vpath = url

        def update_job(prog: int, step: str):
            push_job_update(job_id, prog, step, user_id=user_id, access_token=access_token)

        update_job(60, "Rendering vertical clips & captions...")
        clips_out = [None] * len(clips)
        clip_errors = []

        def get_full_video_fallback():
            with full_video_cache["lock"]:
                if not full_video_cache["path"] or not os.path.exists(full_video_cache["path"]):
                    full_video_cache["path"] = download_video_ingest(url, RAW_UPLOADS_DIR)
                return full_video_cache["path"]

        workers_n = render_worker_count(len(clips))
        per_worker_threads = ffmpeg_threads_for_workers(workers_n)

        def process_clip(i, clip):
            fname = f"clip_{uuid.uuid4().hex[:8]}_{i}.mp4"
            fpath = os.path.join(CLIPS_DIR, fname)
            try:
                if is_yt:
                    section_start = max(0.0, float(clip['startSec']) - 2.0)
                    section_end = float(clip['endSec']) + 2.0
                    use_start = section_start
                    use_end = section_end
                    sec_path = None
                    try:
                        sec_path = download_youtube_section(url, RAW_UPLOADS_DIR, section_start, section_end, i)
                        if sec_path:
                            downloaded_sections.append(sec_path)
                    except Exception as ytdlp_err:
                        logger.warning(f"yt-dlp section download failed for clip {i}, falling back to full video download: {ytdlp_err}")
                        update_job(60 + int((i / max(1, len(clips))) * 20), f"Downloading full source video (clip {i + 1})...")
                        sec_path = get_full_video_fallback()
                        use_start = 0.0
                        use_end = float(clip['endSec'])

                    source_info = probe_source_media(sec_path)
                    adj_start = max(0.0, float(clip['startSec']) - use_start)
                    adj_end = min(source_info["duration"], float(clip['endSec']) - use_start)
                    if adj_end <= adj_start:
                        raise RuntimeError(
                            f"Clip {i + 1} has an invalid time range for the downloaded source "
                            f"({adj_start:.2f}s to {adj_end:.2f}s; source duration "
                            f"{source_info['duration']:.2f}s)."
                        )
                    logger.info(
                        "Render source validated: job=%s clip=%s path=%s size_bytes=%s "
                        "duration=%.3f video_streams=%s audio_streams=%s clip_start=%.3f clip_end=%.3f",
                        job_id, i + 1, sec_path, source_info["size_bytes"],
                        source_info["duration"], source_info["video_streams"],
                        source_info["audio_streams"], adj_start, adj_end,
                    )

                    w_for_clip = []
                    if burn_captions:
                        # Reuse accurate timestamped captions when already available to avoid redundant Whisper calls
                        w_for_clip = source_captions_from_clip(clip, adj_start)
                        if not w_for_clip:
                            try:
                                if os.getenv("GROQ_API_KEY") and sec_path and os.path.exists(sec_path):
                                    clip_whisper_words = transcribe(sec_path)
                                    if clip_whisper_words:
                                        w_for_clip = clip_whisper_words
                            except Exception as w_err:
                                logger.warning(f"Whisper clip transcription fallback for clip {i}: {w_err}")

                    clip_url = transcode_and_upload(sec_path, adj_start, adj_end, fpath, words=w_for_clip, burn_captions=burn_captions, caption_style=caption_style, user_id=user_id, access_token=access_token, aspect_ratio=aspect_ratio, tracking_mode=tracking_mode, source_info=source_info, ffmpeg_threads=per_worker_threads, trim_mode=trim_mode, subtitle_language=subtitle_language, brand_logo_id=brand_logo_id, brand_accent=brand_accent, motion_effect=motion_effect, broll_mode=broll_mode, broll_query=str(clip.get("brollQuery") or clip.get("title") or ""), broll_topic=broll_topic, broll_id=broll_id, hook_title=str(clip.get("title") or ""), broll_cues=clip.get("brollCues") if isinstance(clip.get("brollCues"), list) else None)
                else:
                    source_info = probe_source_media(vpath)
                    start_sec = max(0.0, float(clip['startSec']))
                    end_sec = min(source_info["duration"], float(clip['endSec']))
                    if end_sec <= start_sec:
                        raise RuntimeError(
                            f"Clip {i + 1} has an invalid time range "
                            f"({start_sec:.2f}s to {end_sec:.2f}s; source duration "
                            f"{source_info['duration']:.2f}s)."
                        )
                    logger.info(
                        "Render source validated: job=%s clip=%s path=%s size_bytes=%s "
                        "duration=%.3f video_streams=%s audio_streams=%s clip_start=%.3f clip_end=%.3f",
                        job_id, i + 1, vpath, source_info["size_bytes"],
                        source_info["duration"], source_info["video_streams"],
                        source_info["audio_streams"], start_sec, end_sec,
                    )
                    words_for_render = source_captions_from_clip(clip, start_sec) if burn_captions else []
                    clip_url = transcode_and_upload(vpath, start_sec, end_sec, fpath, words=words_for_render, burn_captions=burn_captions, caption_style=caption_style, user_id=user_id, access_token=access_token, aspect_ratio=aspect_ratio, tracking_mode=tracking_mode, source_info=source_info, ffmpeg_threads=per_worker_threads, trim_mode=trim_mode, subtitle_language=subtitle_language, brand_logo_id=brand_logo_id, brand_accent=brand_accent, motion_effect=motion_effect, broll_mode=broll_mode, broll_query=str(clip.get("brollQuery") or clip.get("title") or ""), broll_topic=broll_topic, broll_id=broll_id, hook_title=str(clip.get("title") or ""), broll_cues=clip.get("brollCues") if isinstance(clip.get("brollCues"), list) else None)

                if clip_url.startswith("/clips/"):
                    clip_url = f"{base}{clip_url}"
                clip['clip_url'] = clip_url
                clip['clipUrl'] = clip_url
                return i, clip
            except Exception as e:
                logger.error(f"Failed to transcode chunk {i}: {e}")
                return i, None, str(e)

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers_n) as executor:
            futures = {executor.submit(process_clip, i, c): i for i, c in enumerate(clips)}
            for future in concurrent.futures.as_completed(futures):
                idx, res_data, *err = future.result()
                if res_data:
                    clips_out[idx] = res_data
                else:
                    errMsg = err[0] if err else "unknown error"
                    clip_errors.append(f"Clip {idx + 1} initial render: {errMsg}")
        # Retry any failed clips with the shared centered-crop safe fallback
        for idx in range(len(clips_out)):
            if clips_out[idx] is None and idx < len(clips):
                clip = clips[idx]
                fname = f"clip_{uuid.uuid4().hex[:8]}_{idx}_retry.mp4"
                fpath = os.path.join(CLIPS_DIR, fname)
                try:
                    logger.info(f"Retrying render for clip {idx + 1} with safe fallback...")
                    sec_start = max(0.0, float(clip.get('startSec', 0)))
                    sec_end = max(sec_start + 3.0, float(clip.get('endSec', sec_start + 15)))
                    if is_yt:
                        sec_path = download_youtube_section(url, RAW_UPLOADS_DIR, sec_start, sec_end, idx)
                        if sec_path:
                            downloaded_sections.append(sec_path)
                        cut_start = 0.0
                        cut_dur = sec_end - sec_start
                    else:
                        sec_path = vpath
                        cut_start = sec_start
                        cut_dur = sec_end - sec_start

                    words_for_retry = source_captions_from_clip(clip, cut_start) if burn_captions else []
                    clip_url = _render_centered_fallback_clip(
                        sec_path, cut_start, cut_dur, fpath,
                        words=words_for_retry, burn_captions=burn_captions, caption_style=caption_style,
                        aspect_ratio=aspect_ratio, user_id=user_id, access_token=access_token, base=base,
                        subtitle_language=subtitle_language, brand_accent=brand_accent,
                    )
                    clip['clip_url'] = clip_url
                    clip['clipUrl'] = clip_url
                    clips_out[idx] = clip
                    logger.info(f"Retry render succeeded for clip {idx + 1}")
                except Exception as retry_err:
                    logger.exception("Retry render failed for job %s clip %s", job_id, idx + 1)
                    clip_errors.append(f"Clip {idx + 1} retry: {retry_err}")

        clips_out = [c for c in clips_out if c is not None]
        if not clips_out:
            detail = "; ".join(clip_errors) if clip_errors else "No clip render results were returned."
            logger.error("All render attempts failed for job %s. Per-clip diagnostics: %s", job_id, detail)
            raise Exception(f"No clips could be rendered into MP4 output. {detail}")

        if modal_volume:
            try:
                modal_volume.commit()
                logger.info("Committed modal_volume after all clips transcoded.")
            except Exception as ve:
                logger.warning(f"Modal volume commit note in render job: {ve}")

        res = {"url": url, "duration": 0, "clips": clips_out, "status": "completed"}
        push_job_update(job_id, progress=100, current_step="Complete", status="completed", result=res, user_id=user_id, access_token=access_token)
    except Exception as e:
        logger.error(f"Render job {job_id} failed: {e}")
        push_job_update(job_id, progress=0, current_step="Failed", status="failed", error=str(e), user_id=user_id, access_token=access_token)
    finally:
        for tmp_sec in downloaded_sections:
            try:
                if tmp_sec and os.path.exists(tmp_sec):
                    os.remove(tmp_sec)
            except OSError:
                pass
        fv_path = full_video_cache.get("path")
        if fv_path and os.path.exists(fv_path):
            try:
                os.remove(fv_path)
            except OSError:
                pass

def execute_job_bg(job_id: str, vpath: str, url_or_name: str, n: int, base: str, user_id: str = None, access_token: str = None, burn_captions: bool = True, clip_duration: str = "auto", caption_style: str = "neon", aspect_ratio: str = "9:16", tracking_mode: str = "smart", trim_mode: str = "natural", subtitle_language: str = "auto", brand_logo_id: str = "", brand_accent: str = "", motion_effect: str = "kinetics", broll_mode: str = "off", broll_topic: str = "", broll_id: str = ""):
    try:
        res = run_pipeline(vpath, url_or_name, n, base, job_id, burn_captions=burn_captions, user_id=user_id, access_token=access_token, clip_duration=clip_duration, caption_style=caption_style, aspect_ratio=aspect_ratio, tracking_mode=tracking_mode, trim_mode=trim_mode, subtitle_language=subtitle_language, brand_logo_id=brand_logo_id, brand_accent=brand_accent, motion_effect=motion_effect, broll_mode=broll_mode, broll_topic=broll_topic, broll_id=broll_id)
        push_job_update(job_id, progress=100, current_step="Complete", status="completed", result=res, user_id=user_id, access_token=access_token)
    except Exception as e:
        logger.error(f"Job {job_id} failed: {e}")
        push_job_update(job_id, progress=0, current_step="Failed", status="failed", error=str(e), user_id=user_id, access_token=access_token)
    finally:
        # Clean up ephemeral ingested/uploaded raw source video immediately after job completion
        try:
            if vpath and RAW_UPLOADS_DIR and os.path.abspath(vpath).startswith(os.path.abspath(RAW_UPLOADS_DIR)) and os.path.exists(vpath):
                os.remove(vpath)
        except OSError:
            pass

@app.post("/api/process")
async def process_video_api(body: ProcessRequest, request: Request):
    enforce_rate_limit(request, "process", max_requests=12, window_seconds=60)
    safe_url = validate_public_media_url(body.url)
    base = str(request.base_url).rstrip("/")
    user_id, access_token = await run_in_threadpool(verify_request_user, request, body.user_id)
    await run_in_threadpool(enforce_daily_quota, request, "clipping", user_id, GUEST_DAILY_CLIP_LIMIT, USER_DAILY_CLIP_LIMIT)
    maybe_schedule_storage_sweep()
    vpath = None
    try:
        vpath = await run_in_threadpool(download_video_ingest, safe_url, RAW_UPLOADS_DIR)
        return await run_in_threadpool(run_pipeline, vpath, safe_url, max(1, min(body.num_clips, 30)), base, None, body.burn_captions, user_id, access_token, body.clip_duration, body.caption_style or "neon", body.aspect_ratio or "9:16", body.tracking_mode or "smart", body.trim_mode or "natural", body.subtitle_language or "auto", body.brand_logo_id or "", body.brand_accent or "", body.motion_effect or "kinetics", body.broll_mode or "off", body.broll_topic or "", body.broll_id or "")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Process failed: {e}")
        raise HTTPException(500, "Video processing failed. Please retry or upload the video file directly.")
    finally:
        if vpath and os.path.exists(vpath):
            try:
                os.remove(vpath)
            except OSError:
                pass

run_background_job_modal = None
run_background_upload_job_modal = None
run_background_render_job_modal = None

@app.post("/api/jobs/render")
def create_render_job_api(body: RenderRequest, background_tasks: BackgroundTasks, request: Request = None):
    enforce_rate_limit(request, "jobs_render", max_requests=12, window_seconds=60)
    if not body.clips: raise HTTPException(400, "Clips cannot be empty")
    safe_source = validate_render_source_target(body.url)
    base = str(request.base_url).rstrip("/") if request else "https://ibeekay1993--clipz-stream-fastapi-app.modal.run"
    user_id, access_token = verify_request_user(request, body.user_id)
    job_id = uuid.uuid4().hex[:12]

    push_job_update(
        job_id=job_id,
        progress=50,
        current_step="Applying your edits and rendering 1080p clips...",
        status="processing",
        user_id=user_id,
        access_token=access_token
    )

    background_tasks.add_task(execute_render_job_bg, job_id, safe_source, body.clips, base, user_id, access_token, body.burn_captions, body.caption_style or "neon", body.aspect_ratio or "9:16", body.tracking_mode or "smart", body.trim_mode or "natural", body.subtitle_language or "auto", body.brand_logo_id or "", body.brand_accent or "", body.motion_effect or "kinetics", body.broll_mode or "off", body.broll_topic or "", body.broll_id or "")
    logger.info(f"Queued render background task for job {job_id}")

    return {"job_id": job_id, "status": "processing"}

@app.post("/api/jobs/create")
def create_job_api(body: ProcessRequest, background_tasks: BackgroundTasks, request: Request = None):
    enforce_rate_limit(request, "jobs_create", max_requests=12, window_seconds=60)
    safe_url = validate_public_media_url(body.url)
    base = str(request.base_url).rstrip("/") if request else "https://ibeekay1993--clipz-stream-fastapi-app.modal.run"
    user_id, access_token = verify_request_user(request, body.user_id)
    enforce_daily_quota(request, "clipping", user_id=user_id, guest_limit=GUEST_DAILY_CLIP_LIMIT, user_limit=USER_DAILY_CLIP_LIMIT)
    enforce_minute_quota(request, user_id=user_id, duration_sec=float(body.live_duration_sec or 120) if body.start_sec is None else max(60.0, float((body.end_sec or 120) - (body.start_sec or 0))))
    maybe_schedule_storage_sweep()
    job_id = uuid.uuid4().hex[:12]

    push_job_update(
        job_id=job_id,
        progress=2,
        current_step="Ingesting video & validating media streams...",
        status="processing",
        user_id=user_id,
        access_token=access_token
    )

    num_c = max(1, min(body.num_clips, 30))

    background_tasks.add_task(
        execute_url_job_bg,
        job_id,
        safe_url,
        num_c,
        base,
        user_id,
        access_token,
        body.burn_captions,
        body.clip_duration,
        body.caption_style or "neon",
        body.aspect_ratio or "9:16",
        body.tracking_mode or "smart",
        max(20, min(int(body.live_duration_sec or 120), 600)),
        body.start_sec,
        body.end_sec,
        body.trim_mode or "natural",
        body.subtitle_language or "auto",
        body.brand_logo_id or "",
        body.brand_accent or "",
        body.motion_effect or "kinetics",
        body.broll_mode or "off",
        body.broll_topic or "",
        body.broll_id or "",
    )
    logger.info(f"Queued URL background task for job {job_id}")

    return {"job_id": job_id, "status": "processing"}

@app.get("/api/jobs/status/{job_id}")
def get_job_status(job_id: str, request: Request):
    # Job IDs are not authorization tokens. Verify the caller before returning
    # any account-owned result, including rendered media URLs.
    record = JOBS.get(job_id)
    if record is None:
        _load_jobs_from_disk(force_reload=True)
        record = JOBS.get(job_id)
    if record is None:
        auth_hdr = (request.headers.get("Authorization") or "").strip() if request else ""
        caller_token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        record = fetch_job_from_supabase(job_id, caller_token=caller_token)
        if record is None and supabase:
            try:
                res = supabase.table("jobs").select("*").eq("job_id", job_id).limit(1).execute()
                record = res.data[0] if res.data else None
            except Exception as e:
                logger.warning(f"Failed to fetch job status from Supabase DB ({job_id}): {e}")
    if record is None:
        raise HTTPException(404, "Job not found")

    owner_id = record.get("user_id")
    if owner_id:
        caller_id, _ = verify_request_user(request)
        if not caller_id:
            raise HTTPException(401, "Sign in to view this processing job.")
        if caller_id != owner_id:
            raise HTTPException(403, "You do not have access to this processing job.")
    return record

@app.post("/api/brand-kit/logo")
async def upload_brand_kit_logo(request: Request, file: UploadFile = File(...)):
    """Upload, sanitize, resize, and store a creator's transparent PNG brand watermark cleanly."""
    enforce_rate_limit(request, "brand_logo", max_requests=15, window_seconds=60)
    raw = await file.read(2 * 1024 * 1024 + 1)
    if not raw:
        raise HTTPException(400, "Choose a PNG, WebP, or JPG logo image first.")
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(413, "Brand logo must be under 2 MB.")

    def _sanitize_and_save() -> Tuple[str, str]:
        import cv2
        import numpy as np

        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
        if img is None or img.size == 0:
            raise HTTPException(415, "Could not decode image file. Upload a valid PNG, JPG, or WebP logo.")
        h, w = img.shape[:2]
        if max(h, w) > 420:
            scale = 420.0 / float(max(h, w))
            img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
        ok, enc = cv2.imencode(".png", img)
        if not ok:
            raise HTTPException(500, "Could not encode logo into PNG.")
        os.makedirs(BRAND_LOGOS_DIR, exist_ok=True)
        logo_id = f"logo_{uuid.uuid4().hex[:12]}.png"
        out_p = os.path.join(BRAND_LOGOS_DIR, logo_id)
        with open(out_p, "wb") as lf:
            lf.write(enc.tobytes())
        if modal_volume:
            try:
                modal_volume.commit()
            except Exception:
                pass
        return logo_id, out_p

    logo_id, _ = await run_in_threadpool(_sanitize_and_save)
    base = str(request.base_url).rstrip("/")
    return {"logo_id": logo_id, "preview_url": f"{base}/api/brand-kit/logo/{logo_id}"}


@app.get("/api/brand-kit/logo/{logo_id}")
async def get_brand_kit_logo(logo_id: str):
    """Serve a previously uploaded sanitized brand kit PNG logo."""
    logo_path = await run_in_threadpool(resolve_brand_logo_path, logo_id)
    if not logo_path:
        raise HTTPException(404, "Brand logo not found.")
    return FileResponse(logo_path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@app.post("/api/broll/upload")
async def upload_custom_broll_api(request: Request, file: UploadFile = File(...)):
    """Upload a custom B-roll MP4/MOV/WEBM clip (<=40 MB) or PNG/JPG image (<=8 MB) for cutaway overlays."""
    enforce_rate_limit(request, "broll_upload", max_requests=12, window_seconds=60)
    raw_name = (file.filename or "").lower()
    ext = os.path.splitext(raw_name)[1] or ""
    is_img = ext in (".png", ".jpg", ".jpeg", ".webp")
    is_vid = ext in (".mp4", ".mov", ".webm", ".m4v")
    if not (is_img or is_vid):
        raise HTTPException(415, "Upload an MP4/MOV/WEBM clip or PNG/JPG/WebP image for B-roll.")
    max_b = broll_engine.MAX_BROLL_IMAGE_BYTES if is_img else 40 * 1024 * 1024
    raw = await file.read(max_b + 1)
    if not raw:
        raise HTTPException(400, "Selected B-roll file is empty.")
    if len(raw) > max_b:
        raise HTTPException(413, "B-roll file exceeds size limit (8 MB image / 40 MB video).")

    def _save_broll() -> Tuple[str, str]:
        os.makedirs(BROLL_DIR, exist_ok=True)
        if is_img:
            import cv2
            import numpy as np
            arr = np.frombuffer(raw, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is None or img.size == 0:
                raise HTTPException(415, "Could not read image file.")
            h, w = img.shape[:2]
            if max(h, w) > 1920:
                scale = 1920.0 / float(max(h, w))
                img = cv2.resize(img, (max(2, int(w * scale)), max(2, int(h * scale))), interpolation=cv2.INTER_AREA)
            ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok:
                raise HTTPException(500, "Could not encode B-roll image.")
            bid = f"broll_{uuid.uuid4().hex[:12]}.jpg"
            with open(os.path.join(BROLL_DIR, bid), "wb") as bf:
                bf.write(enc.tobytes())
            kind = "image"
        else:
            save_ext = ".mp4" if ext == ".m4v" else ext
            bid = f"broll_{uuid.uuid4().hex[:12]}{save_ext}"
            out_p = os.path.join(BROLL_DIR, bid)
            with open(out_p, "wb") as bf:
                bf.write(raw)
            probe_source_media(out_p)
            kind = "video"
        if modal_volume:
            try:
                modal_volume.commit()
            except Exception:
                pass
        return bid, kind

    broll_id, kind = await run_in_threadpool(_save_broll)
    return {"broll_id": broll_id, "kind": kind}


@app.post("/api/upload")
async def upload_video_api(request: Request, background_tasks: BackgroundTasks, file: UploadFile = File(...), num_clips: int = Form(3), clip_duration: str = Form("auto"), user_id: Optional[str] = Form(None), burn_captions: bool = Form(True), caption_style: str = Form("neon"), aspect_ratio: str = Form("9:16"), tracking_mode: str = Form("smart"), trim_mode: str = Form("natural"), subtitle_language: str = Form("auto"), brand_logo_id: str = Form(""), brand_accent: str = Form(""), motion_effect: str = Form("kinetics"), broll_mode: str = Form("off"), broll_topic: str = Form(""), broll_id: str = Form("")):
    enforce_rate_limit(request, "upload", max_requests=10, window_seconds=60)
    base = str(request.base_url).rstrip("/")
    verified_user_id, access_token = await run_in_threadpool(verify_request_user, request, user_id)
    await run_in_threadpool(enforce_daily_quota, request, "clipping", verified_user_id, GUEST_DAILY_CLIP_LIMIT, USER_DAILY_CLIP_LIMIT)
    maybe_schedule_storage_sweep()
    ext = (os.path.splitext(file.filename or "")[1] or ".mp4").lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Unsupported file format. Please upload an MP4, MKV, WEBM, or MOV video.")
    job_id = uuid.uuid4().hex[:12]
    vpath = os.path.join(RAW_UPLOADS_DIR, f"uploaded_{job_id}{ext}")
    try:
        # Stream the multipart upload to disk in bounded chunks with strict size enforcement.
        uploaded_bytes = 0
        with open(vpath, "wb") as buffer:
            while True:
                chunk = await file.read(8 * 1024 * 1024)
                if not chunk:
                    break
                uploaded_bytes += len(chunk)
                if uploaded_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit.")
                buffer.write(chunk)
            buffer.flush()
            await run_in_threadpool(os.fsync, buffer.fileno())

        if uploaded_bytes == 0:
            raise HTTPException(status_code=400, detail="The uploaded file is empty. Please choose a video and try again.")

        # Persist uploaded file metadata non-blockingly so other polling requests stay responsive
        if modal_volume:
            try:
                await run_in_threadpool(modal_volume.commit)
            except Exception as ve:
                logger.warning(f"Modal volume commit note after upload: {ve}")

        logger.info("Upload received: job=%s filename=%s bytes=%s", job_id, file.filename, uploaded_bytes)

        await run_in_threadpool(
            push_job_update,
            job_id, 5, "File uploaded successfully. Preparing AI pipeline...",
            "processing", None, None, verified_user_id, access_token,
        )

        num_c = max(1, min(num_clips, 30))

        background_tasks.add_task(execute_job_bg, job_id, vpath, file.filename, num_c, base, verified_user_id, access_token, burn_captions, clip_duration, caption_style, aspect_ratio, tracking_mode, trim_mode, subtitle_language, brand_logo_id, brand_accent, motion_effect, broll_mode, broll_topic, broll_id)
        logger.info(f"Queued uploaded file background task for job {job_id}")

        return {"job_id": job_id, "status": "processing"}
    except HTTPException:
        try:
            if os.path.exists(vpath):
                os.remove(vpath)
        except OSError:
            logger.warning("Could not remove incomplete upload file for job %s", job_id)
        raise
    except Exception as e:
        try:
            if os.path.exists(vpath):
                os.remove(vpath)
        except OSError:
            logger.warning("Could not remove incomplete upload file for job %s", job_id)
        logger.exception("Upload failed for job %s", job_id)
        raise HTTPException(500, "The video could not be accepted. Please retry the upload.") from e


ALLOWED_AUDIO_ANALYZE_EXTENSIONS = {".m4a", ".mp3", ".webm", ".ogg", ".opus", ".aac", ".wav", ".mp4"}


def _select_clips_from_words(words: List[dict], n: int, clip_duration: str) -> List[dict]:
    """Select ranked non-overlapping viral clip windows + word captions from transcribed words."""
    min_sec, _target_sec, max_sec = parse_duration_target(clip_duration)
    chunks = semantic_chunks(words, min_sec=min_sec, max_sec=max_sec)
    if not chunks and words:
        first_s = max(0.0, words[0]["startMs"] / 1000.0)
        last_e = max(first_s + 1.5, words[-1]["endMs"] / 1000.0)
        chunks = [Chunk(start=first_s, end=last_e, text=" ".join(w["word"] for w in words), words=list(words), score=80, viable=True)]
    if not chunks:
        raise RuntimeError("Speech was transcribed, but no suitable clip segments could be formed.")

    try:
        ai_analysis = orchestrate_multi_ai_pipeline(chunks, n)
    except Exception as ae:
        logger.warning(f"AI clip analysis unavailable, using heuristic chunk scores: {ae}")
        ai_analysis = []

    chosen_chunks: List[Tuple[Chunk, str]] = []
    if ai_analysis:
        seen_cids = set()
        for la in ai_analysis:
            try:
                cid = int(la.get("chunk_id", -1))
            except (TypeError, ValueError):
                continue
            if 0 <= cid < len(chunks) and cid not in seen_cids:
                seen_cids.add(cid)
                c = chunks[cid]
                c.score = int(la.get("viralScore") or 85)
                c.hook = str(la.get("hookType") or "General")
                c.reasons = [str(la.get("viralReason") or "High-engagement viral hook")]
                c.broll_query = str(la.get("brollQuery") or "")
                c.broll_cues = la.get("brollCues") if isinstance(la.get("brollCues"), list) else []
                c.social_caption = str(la.get("socialCaption") or "").strip()
                raw_ht = la.get("hashtags")
                c.hashtags = [str(x).strip() for x in raw_ht] if isinstance(raw_ht, list) else []
                chosen_title = str(la.get("title") or c.title()).strip() or c.title()
                chosen_chunks.append((c, chosen_title))

    if len(chosen_chunks) < n:
        scored = [score(c, min_sec=min_sec, max_sec=max_sec) for c in chunks]
        for hc in select(scored, n):
            if len(chosen_chunks) >= n:
                break
            if not any(max(cc[0].start, hc.start) < min(cc[0].end, hc.end) for cc in chosen_chunks):
                chosen_chunks.append((hc, hc.title()))

    chosen_chunks = fill_requested_chunks(chosen_chunks, n, candidates=chunks)
    clips_out = []
    for i, (chunk, title_text) in enumerate(chosen_chunks):
        social_caption, hashtags = build_social_caption_and_hashtags(title_text, chunk)
        clips_out.append({
            "id": i,
            "title": title_text,
            "startSec": round(chunk.start, 2),
            "endSec": round(chunk.end, 2),
            "durationSec": round(chunk.duration, 1),
            "viralScore": chunk.score or 85,
            "viralReason": chunk.reasons[0] if chunk.reasons else "High-engagement clip",
            "hookType": chunk.hook,
            "captions": response_captions_for_chunk(chunk),
            "socialCaption": social_caption,
            "hashtags": hashtags,
            "brollQuery": getattr(chunk, "broll_query", ""),
            "brollCues": getattr(chunk, "broll_cues", []),
        })
    return clips_out


@app.post("/api/jobs/analyze-audio")
async def analyze_audio_for_clips_api(
    request: Request,
    file: UploadFile = File(...),
    num_clips: int = Form(3),
    clip_duration: str = Form("auto"),
):
    """Fast audio-first AI selection: transcribe compact audio & pick clip windows without uploading full video."""
    enforce_rate_limit(request, "analyze_audio", max_requests=15, window_seconds=60)
    ext = (os.path.splitext(file.filename or "")[1] or ".m4a").lower()
    if ext not in ALLOWED_AUDIO_ANALYZE_EXTENSIONS:
        raise HTTPException(415, "Unsupported audio format.")
    os.makedirs(RAW_UPLOADS_DIR, exist_ok=True)
    audio_path = os.path.join(RAW_UPLOADS_DIR, f"audio_in_{uuid.uuid4().hex[:10]}{ext}")
    try:
        total = 0
        with open(audio_path, "wb") as buf:
            while True:
                chunk = await file.read(4 * 1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 150 * 1024 * 1024:
                    raise HTTPException(413, "Audio track exceeds 150 MB limit.")
                buf.write(chunk)
        if total == 0:
            raise HTTPException(400, "Uploaded audio is empty.")

        def _analyze_sync():
            words = transcribe(audio_path)
            clips_list = _select_clips_from_words(words, max(1, min(num_clips, 30)), clip_duration)
            dur = round(words[-1]["endMs"] / 1000.0, 1) if words else get_duration(audio_path)
            return {"ok": True, "duration": dur, "clips": clips_list}

        return await run_in_threadpool(_analyze_sync)
    finally:
        try:
            if os.path.exists(audio_path):
                os.remove(audio_path)
        except OSError:
            pass


def execute_sections_render_bg(
    job_id: str,
    section_entries: List[dict],
    base: str,
    user_id: str = None,
    access_token: str = None,
    burn_captions: bool = True,
    caption_style: str = "neon",
    aspect_ratio: str = "9:16",
    tracking_mode: str = "smart",
    trim_mode: str = "natural",
    subtitle_language: str = "auto",
    brand_logo_id: str = "",
    brand_accent: str = "",
    motion_effect: str = "kinetics",
    broll_mode: str = "off",
    broll_topic: str = "",
    broll_id: str = "",
):
    """Render pre-selected clip section files uploaded from the phone across parallel Modal containers."""
    try:
        clips_out = [None] * len(section_entries)
        clip_errors = []
        total = max(1, len(section_entries))

        specs = []
        for i, entry in enumerate(section_entries):
            fpath_in = entry["file_path"]
            meta = entry["meta"]
            fname = f"clip_{uuid.uuid4().hex[:8]}_{i}.mp4"
            fpath_out = os.path.join(CLIPS_DIR, fname)
            try:
                info = probe_source_media(fpath_in)
                sec_dur = float(info["duration"])
                offset_in_file = max(0.0, float(entry.get("trim_start_sec", 0.0)))
                target_dur = max(3.0, float(meta.get("endSec", sec_dur)) - float(meta.get("startSec", 0.0)))
                render_start = min(offset_in_file, max(0.0, sec_dur - 3.0))
                render_end = min(sec_dur, render_start + target_dur)
                if render_end <= render_start:
                    render_start = 0.0
                    render_end = sec_dur

                words_for_clip = source_captions_from_clip(meta, render_start) if burn_captions else []
                if burn_captions and not words_for_clip:
                    try:
                        if os.getenv("GROQ_API_KEY"):
                            words_for_clip = transcribe(fpath_in)
                    except Exception as w_err:
                        logger.warning(f"Section caption fallback note ({i}): {w_err}")

                specs.append({
                    "index": i,
                    "src": fpath_in,
                    "start": render_start,
                    "end": render_end,
                    "out": fpath_out,
                    "words": words_for_clip,
                    "burn_captions": burn_captions and bool(words_for_clip),
                    "caption_style": caption_style,
                    "user_id": user_id,
                    "access_token": access_token,
                    "aspect_ratio": aspect_ratio,
                    "tracking_mode": tracking_mode,
                    "source_info": info,
                    "trim_mode": trim_mode,
                    "subtitle_language": subtitle_language,
                    "brand_logo_id": brand_logo_id,
                    "brand_accent": brand_accent,
                    "motion_effect": motion_effect,
                    "broll_mode": broll_mode,
                    "broll_query": str(meta.get("brollQuery") or meta.get("title") or ""),
                    "broll_cues": meta.get("brollCues") if isinstance(meta.get("brollCues"), list) else [],
                    "broll_topic": broll_topic,
                    "broll_id": broll_id,
                    "hook_title": str(meta.get("title") or ""),
                    "base": base,
                })
            except Exception as prep_exc:
                logger.error(f"Section clip {i} prep failed: {prep_exc}")
                clip_errors.append(f"Clip {i + 1}: {prep_exc}")

        def _on_section_done(done_n: int, tot_n: int, _res: dict):
            push_job_update(
                job_id,
                progress=76 + int((done_n / max(1, tot_n)) * 20),
                current_step=f"Rendered clip {done_n} of {tot_n}...",
                user_id=user_id,
                access_token=access_token,
            )

        render_results = dispatch_clip_renders_parallel(specs, progress_cb=_on_section_done)
        for s in specs:
            idx = int(s["index"])
            rr = render_results.get(idx)
            if rr and rr.get("ok") and rr.get("clip_url"):
                out_item = dict(section_entries[idx]["meta"])
                out_item["clipUrl"] = rr["clip_url"]
                out_item["clip_url"] = rr["clip_url"]
                clips_out[idx] = out_item
            else:
                clip_errors.append(f"Clip {idx + 1}: {(rr or {}).get('error') or 'render error'}")

        final_clips = [c for c in clips_out if c is not None]
        if not final_clips:
            raise Exception(f"No clips could be rendered into MP4 output. {'; '.join(clip_errors)}")

        if modal_volume:
            try:
                modal_volume.commit()
            except Exception:
                pass

        res = {"url": "on-device-sections", "duration": 0, "clips": final_clips, "status": "completed"}
        push_job_update(job_id, progress=100, current_step="Complete", status="completed", result=res, user_id=user_id, access_token=access_token)
    except Exception as e:
        logger.error(f"Section render job {job_id} failed: {e}")
        push_job_update(job_id, progress=0, current_step="Failed", status="failed", error=str(e), user_id=user_id, access_token=access_token)
    finally:
        for ent in section_entries:
            try:
                if ent.get("file_path") and os.path.exists(ent["file_path"]):
                    os.remove(ent["file_path"])
            except OSError:
                pass


@app.post("/api/jobs/render-sections")
async def render_uploaded_sections_api(
    request: Request,
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(...),
    clips_json: str = Form(...),
    offsets_json: str = Form("[]"),
    user_id: Optional[str] = Form(None),
    burn_captions: bool = Form(True),
    caption_style: str = Form("neon"),
    aspect_ratio: str = Form("9:16"),
    tracking_mode: str = Form("smart"),
    trim_mode: str = Form("natural"),
    subtitle_language: str = Form("auto"),
    brand_logo_id: str = Form(""),
    brand_accent: str = Form(""),
    motion_effect: str = Form("kinetics"),
    broll_mode: str = Form("off"),
    broll_topic: str = Form(""),
    broll_id: str = Form(""),
):
    """Render pre-cut section MP4s uploaded directly by Clipz Android after /api/jobs/analyze-audio."""
    enforce_rate_limit(request, "upload", max_requests=10, window_seconds=60)
    base = str(request.base_url).rstrip("/")
    verified_user_id, access_token = await run_in_threadpool(verify_request_user, request, user_id)
    await run_in_threadpool(enforce_daily_quota, request, "clipping", verified_user_id, GUEST_DAILY_CLIP_LIMIT, USER_DAILY_CLIP_LIMIT)
    maybe_schedule_storage_sweep()

    try:
        clips_meta = json.loads(clips_json)
        offsets_list = json.loads(offsets_json or "[]")
    except Exception:
        raise HTTPException(400, "Invalid clip metadata payload.")
    if not isinstance(clips_meta, list) or not clips_meta or len(files) != len(clips_meta):
        raise HTTPException(400, "Uploaded section files must match clip metadata.")

    job_id = uuid.uuid4().hex[:12]
    os.makedirs(RAW_UPLOADS_DIR, exist_ok=True)
    entries = []
    total_bytes = 0
    try:
        for idx, up in enumerate(files):
            ext = (os.path.splitext(up.filename or "")[1] or ".mp4").lower()
            if ext not in ALLOWED_UPLOAD_EXTENSIONS:
                ext = ".mp4"
            sec_path = os.path.join(RAW_UPLOADS_DIR, f"sec_{job_id}_{idx}{ext}")
            with open(sec_path, "wb") as buf:
                while True:
                    chunk = await up.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_UPLOAD_BYTES:
                        raise HTTPException(413, f"Total upload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.")
                    buf.write(chunk)
            trim_off = float(offsets_list[idx]) if idx < len(offsets_list) else 0.0
            entries.append({"file_path": sec_path, "meta": clips_meta[idx], "trim_start_sec": trim_off})

        if modal_volume:
            try:
                await run_in_threadpool(modal_volume.commit)
            except Exception:
                pass

        await run_in_threadpool(
            push_job_update,
            job_id, 76, "Rendering vertical clips & captions...",
            "processing", None, None, verified_user_id, access_token,
        )
        background_tasks.add_task(
            execute_sections_render_bg,
            job_id, entries, base, verified_user_id, access_token, burn_captions, caption_style, aspect_ratio, tracking_mode, trim_mode, subtitle_language, brand_logo_id, brand_accent, motion_effect, broll_mode, broll_topic, broll_id,
        )
        return {"job_id": job_id, "status": "processing"}
    except Exception:
        for ent in entries:
            try:
                if os.path.exists(ent["file_path"]):
                    os.remove(ent["file_path"])
            except OSError:
                pass
        raise

@app.get("/clips/{filename}")
async def serve_clip(filename: str, download: bool = False, name: Optional[str] = None):
    if os.path.basename(filename) != filename or ".." in filename:
        raise HTTPException(400, "Invalid clip filename")
    path = os.path.join(CLIPS_DIR, filename)
    if not os.path.exists(path) and modal_volume:
        try:
            await run_in_threadpool(modal_volume.reload)
        except Exception as ve:
            logger.warning(f"Modal volume reload note before serving clip: {ve}")
    if not os.path.exists(path):
        raise HTTPException(404, "Clip not found")

    if download:
        dl_name = name or filename
        if dl_name.lower().endswith(".mp4"):
            pass
        else:
            dl_name += ".mp4"
        safe_dl_name = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', dl_name)
        return FileResponse(
            path,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_dl_name}"',
                "Access-Control-Expose-Headers": "Content-Disposition"
            }
        )
    return FileResponse(path, media_type="image/jpeg" if filename.lower().endswith(".jpg") else "video/mp4")


DEFAULT_SHARE_OG_IMAGE = "https://studio.claimspilot.online/og-preview.jpg"
CLIPZ_MODAL_PUBLIC_BASE = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run"


def resolve_trusted_clip_share_urls(clip_url: str, check_remote_poster: bool = True) -> Tuple[str, str, int, int]:
    """Validate a shared clip URL against local clips/storage hosts and return (video_url, poster_url, img_w, img_h)."""
    raw = (clip_url or "").strip()
    if not raw:
        raise HTTPException(400, "Clip URL is required.")

    # Normalize relative /clips/... path to public HTTPS Modal stream
    if raw.startswith("/clips/"):
        raw = f"{CLIPZ_MODAL_PUBLIC_BASE}{raw}"

    parsed = urlsplit(raw)
    if parsed.scheme != "https":
        raise HTTPException(400, "Shared clip URL must use HTTPS.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    modal_host = (urlsplit(CLIPZ_MODAL_PUBLIC_BASE).hostname or "").strip().lower()
    clean_path = parsed.path or ""

    is_local_modal = host == modal_host and clean_path.startswith("/clips/")
    if not is_local_modal:
        raw = validate_allowed_storage_download_url(raw)
        clean_path = urlsplit(raw).path or ""

    filename = os.path.basename(clean_path)
    if not filename or ".." in clean_path or not filename.lower().endswith(".mp4"):
        raise HTTPException(400, "Shared URL must reference an MP4 clip.")

    poster_candidate = re.sub(r"\.mp4$", ".jpg", f"{parsed.scheme}://{parsed.netloc}{clean_path}", flags=re.IGNORECASE)
    if is_local_modal:
        local_poster = os.path.join(CLIPS_DIR, re.sub(r"\.mp4$", ".jpg", filename, flags=re.IGNORECASE))
        if os.path.isfile(local_poster):
            return raw, poster_candidate, 1080, 1920
        return raw, DEFAULT_SHARE_OG_IMAGE, 1200, 630

    if check_remote_poster:
        try:
            with socket_guard_scope(enabled=True):
                head_res = requests.head(poster_candidate, allow_redirects=False, timeout=1.5)
            if head_res.status_code == 200:
                return raw, poster_candidate, 1080, 1920
        except Exception:
            pass
    return raw, DEFAULT_SHARE_OG_IMAGE, 1200, 630


@app.get("/share/clip", response_class=HTMLResponse)
async def share_clip_preview_page(v: str = "", f: str = "", m: str = "", t: Optional[str] = ""):
    """Server-rendered watch page with Open Graph & Twitter video/image cards for social link previews."""
    raw_v = (v or "").strip()
    if not raw_v and f:
        clean_f = f.strip().lstrip("/")
        if R2_PUBLIC_BASE_URL and ".." not in clean_f:
            raw_v = f"{R2_PUBLIC_BASE_URL.rstrip('/')}/{clean_f}"
    elif not raw_v and m:
        clean_m = os.path.basename(m.strip())
        if clean_m:
            raw_v = f"/clips/{clean_m}"
    video_url, poster_url, img_w, img_h = await run_in_threadpool(resolve_trusted_clip_share_urls, raw_v, True)
    clean_title = re.sub(r"\s+", " ", (t or "").strip())[:96] or "Clipz Vertical Clip"
    esc_title = html.escape(clean_title, quote=True)
    esc_desc = html.escape("Watch and download this captioned vertical clip created in Clipz Studio.", quote=True)
    esc_video = html.escape(video_url, quote=True)
    esc_poster = html.escape(poster_url, quote=True)
    share_canonical = f"https://studio.claimspilot.online/clip?{urlencode({'v': video_url, 't': clean_title})}"
    esc_canonical = html.escape(share_canonical, quote=True)
    dl_href = html.escape(f"{CLIPZ_MODAL_PUBLIC_BASE}/api/download?{urlencode({'url': video_url, 'name': clean_title})}", quote=True)

    page_html = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <title>{esc_title} — Clipz</title>
    <meta name="description" content="{esc_desc}">
    <link rel="canonical" href="{esc_canonical}">
    <link rel="icon" type="image/png" href="https://studio.claimspilot.online/clipz-logo.png">
    <meta property="og:site_name" content="Clipz">
    <meta property="og:type" content="website">
    <meta property="og:url" content="{esc_canonical}">
    <meta property="og:title" content="{esc_title}">
    <meta property="og:description" content="{esc_desc}">
    <meta property="og:image" content="{esc_poster}">
    <meta property="og:image:secure_url" content="{esc_poster}">
    <meta property="og:image:type" content="image/jpeg">
    <meta property="og:image:width" content="{img_w}">
    <meta property="og:image:height" content="{img_h}">
    <meta property="og:video" content="{esc_video}">
    <meta property="og:video:secure_url" content="{esc_video}">
    <meta property="og:video:type" content="video/mp4">
    <meta property="og:video:width" content="1080">
    <meta property="og:video:height" content="1920">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:url" content="{esc_canonical}">
    <meta name="twitter:title" content="{esc_title}">
    <meta name="twitter:description" content="{esc_desc}">
    <meta name="twitter:image" content="{esc_poster}">
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            min-height: 100vh;
            background: #0f1318;
            color: #eef2f6;
            font: 400 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            padding: 24px 16px;
        }}
        .wrap {{
            width: min(420px, 100%);
            background: #171c23;
            border: 1px solid rgba(236, 241, 248, 0.12);
            border-radius: 16px;
            overflow: hidden;
            box-shadow: 0 24px 60px rgba(0,0,0,0.45);
        }}
        video {{
            width: 100%;
            max-height: 70vh;
            display: block;
            background: #0b0e12;
        }}
        .meta {{ padding: 16px; display: grid; gap: 12px; }}
        .title {{ font-size: 16px; font-weight: 600; color: #eef2f6; line-height: 1.35; }}
        .actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
        .btn {{
            flex: 1;
            min-width: 130px;
            height: 40px;
            padding: 0 14px;
            border-radius: 9px;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            text-decoration: none;
            font-size: 13.5px;
            font-weight: 600;
        }}
        .btn-primary {{ background: #eef2f6; color: #0b0e12; }}
        .btn-secondary {{ background: #202630; color: #eef2f6; border: 1px solid rgba(236,241,248,0.14); }}
    </style>
</head>
<body>
    <main class="wrap">
        <video src="{esc_video}" poster="{esc_poster}" controls playsinline preload="metadata"></video>
        <div class="meta">
            <h1 class="title">{esc_title}</h1>
            <div class="actions">
                <a class="btn btn-primary" href="{dl_href}" download>Download MP4</a>
                <a class="btn btn-secondary" href="https://studio.claimspilot.online/studio.html">Open Clipz Studio</a>
            </div>
        </div>
    </main>
</body>
</html>"""
    return HTMLResponse(content=page_html, headers={"Cache-Control": "public, max-age=300"})

@app.get("/api/download")
async def download_clip_endpoint(url: str, name: Optional[str] = "clip"):
    """Dedicated download endpoint that forces Content-Disposition: attachment for mobile & desktop downloads."""
    dl_name = name or "clip"
    if not dl_name.lower().endswith(".mp4"):
        dl_name += ".mp4"
    safe_dl_name = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', dl_name)

    # 1. Check if the URL points to a local clip on this server (strict basename check)
    clean_url = url.split("?")[0]
    filename = os.path.basename(clean_url)
    if filename and ".." not in filename:
        local_path = os.path.join(CLIPS_DIR, filename)
        if os.path.isfile(local_path):
            return FileResponse(
                local_path,
                media_type="application/octet-stream",
                headers={
                    "Content-Disposition": f'attachment; filename="{safe_dl_name}"',
                    "Access-Control-Expose-Headers": "Content-Disposition"
                }
            )

    # 2. External proxy: strictly allowlist configured Supabase Storage HTTPS host & disable redirects (SSRF defense)
    safe_external_url = await run_in_threadpool(validate_allowed_storage_download_url, url)
    session = None
    try:
        import aiohttp
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, connect=20, sock_read=120)
        )
        upstream = await session.get(safe_external_url, allow_redirects=False)
    except Exception as e:
        if session:
            await session.close()
        logger.warning(f"Could not open clip download stream: {e}")
        raise HTTPException(502, "Could not retrieve the clip for download.") from e

    if upstream.status != 200:
        status = upstream.status
        upstream.release()
        await session.close()
        raise HTTPException(502, f"Clip storage returned HTTP {status}.")

    async def file_stream():
        try:
            async for chunk in upstream.content.iter_chunked(64 * 1024):
                yield chunk
        finally:
            upstream.release()
            await session.close()

    return StreamingResponse(
        file_stream(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_dl_name}"',
            "Access-Control-Expose-Headers": "Content-Disposition"
        }
    )

class DownloaderInspectRequest(BaseModel):
    url: str


class DownloaderFetchRequest(BaseModel):
    url: str
    quality: str = "best_mp4"
    live_duration_sec: int = 120
    start_sec: Optional[float] = None
    end_sec: Optional[float] = None


class DownloaderCaptionRequest(BaseModel):
    title: str
    uploader: str = ""
    platform: str = ""
    url: str = ""
    tone: str = "punchy"
    file_id: str = ""
    description: str = ""


class YouTubeIntelligenceRequest(BaseModel):
    url: str


def validate_public_media_url(raw_url: str) -> str:
    """Validate that a user-provided media URL is a public http/https URL (blocks SSRF & DNS rebinding)."""
    try:
        cleaned = validate_public_http_url(raw_url, allow_dns_failure=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if is_youtube_url(cleaned):
        return normalize_youtube_url(cleaned)
    return cleaned


def detect_media_platform(url: str, extractor: str = "") -> str:
    combined = f"{url} {extractor}".lower()
    if "tiktok" in combined:
        return "TikTok"
    if "youtube" in combined or "youtu.be" in combined:
        return "YouTube"
    if "instagram" in combined:
        return "Instagram"
    if "facebook" in combined or "fb.watch" in combined:
        return "Facebook"
    if "twitter" in combined or "x.com" in combined:
        return "X (Twitter)"
    if "pinterest" in combined or "pin.it" in combined:
        return "Pinterest"
    if "twitch" in combined:
        return "Twitch"
    if "kick.com" in combined:
        return "Kick"
    if "vimeo" in combined:
        return "Vimeo"
    if "reddit" in combined:
        return "Reddit"
    if extractor:
        return extractor.split(":")[0].capitalize()
    return "Web Video"


_MEDIA_INSPECT_CACHE: "OrderedDict[str, Tuple[float, dict, dict]]" = OrderedDict()
_MEDIA_INSPECT_LOCK = threading.Lock()


def _get_cached_inspect(url: str, max_age: float = 300.0) -> Optional[Tuple[dict, dict]]:
    now = time.time()
    with _MEDIA_INSPECT_LOCK:
        entry = _MEDIA_INSPECT_CACHE.get(url)
        if not entry:
            return None
        ts, payload, raw_info = entry
        if now - ts > max_age:
            del _MEDIA_INSPECT_CACHE[url]
            return None
        _MEDIA_INSPECT_CACHE.move_to_end(url)
        return dict(payload), dict(raw_info)


def _set_cached_inspect(url: str, payload: dict, raw_info: dict) -> None:
    now = time.time()
    with _MEDIA_INSPECT_LOCK:
        _MEDIA_INSPECT_CACHE[url] = (now, dict(payload), dict(raw_info))
        _MEDIA_INSPECT_CACHE.move_to_end(url)
        for k in list(_MEDIA_INSPECT_CACHE.keys()):
            if now - _MEDIA_INSPECT_CACHE[k][0] > 300.0:
                del _MEDIA_INSPECT_CACHE[k]
        while len(_MEDIA_INSPECT_CACHE) > 128:
            _MEDIA_INSPECT_CACHE.popitem(last=False)


def _inspect_media_sync(url: str) -> dict:
    cached = _get_cached_inspect(url)
    if cached:
        return cached[0]

    is_yt = is_youtube_url(url)
    is_tt = is_tiktok_url(url)
    if is_tt:
        info = _inspect_tiktok_parallel(url)
    else:
        info = _run_yt_dlp_with_fallback(
            {"skip_download": True, "writesubtitles": False, "writeautomaticsub": False, "ignore_no_formats_error": True},
            is_yt,
            lambda ydl: ydl.extract_info(url, download=False),
            source_url=url,
        )
    if info and "entries" in info and info["entries"]:
        info = next((e for e in info["entries"] if e), info)
    if not info:
        raise RuntimeError("No downloadable media found at this link.")

    platform = detect_media_platform(url, info.get("extractor_key") or info.get("extractor") or "")
    is_live = bool(info.get("is_live") or info.get("live_status") == "is_live")
    formats = info.get("formats") or []
    heights = sorted({int(f.get("height") or 0) for f in formats if f.get("vcodec") not in (None, "none") and (f.get("height") or 0) > 0}, reverse=True)
    max_height = heights[0] if heights else 1080

    def _estimate_size(target_h: Optional[int], is_audio: bool = False) -> Optional[int]:
        if is_live:
            return None
        if is_audio:
            audio_fmts = [f for f in formats if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]
            sizes = [int(f.get("filesize") or f.get("filesize_approx") or 0) for f in audio_fmts]
            sizes = [s for s in sizes if s > 0]
            return max(sizes) if sizes else None
        video_fmts = [
            f for f in formats
            if f.get("vcodec") not in (None, "none") and (f.get("height") or 0) <= (target_h or 1080)
        ]
        sizes = [int(f.get("filesize") or f.get("filesize_approx") or 0) for f in video_fmts]
        sizes = [s for s in sizes if s > 0]
        return max(sizes) if sizes else None

    options = [
        {
            "id": "best_mp4",
            "label": f"HD Video ({min(max_height, 1080)}p MP4)" if max_height >= 720 else "Best Video (MP4)",
            "badge": "Live Window" if is_live else ("No Watermark" if platform in ("TikTok", "Instagram", "Pinterest") else "Best Quality"),
            "ext": "mp4",
            "type": "video",
            "filesize_bytes": _estimate_size(1080),
        }
    ]
    if max_height > 720:
        options.append({
            "id": "720p_mp4",
            "label": "Standard HD (720p MP4)",
            "badge": "Balanced",
            "ext": "mp4",
            "type": "video",
            "filesize_bytes": _estimate_size(720),
        })
    if max_height > 480:
        options.append({
            "id": "480p_mp4",
            "label": "Data Saver (480p MP4)",
            "badge": "Fast Download",
            "ext": "mp4",
            "type": "video",
            "filesize_bytes": _estimate_size(480),
        })
    options.append({
        "id": "audio_mp3",
        "label": "Audio Only (MP3)",
        "badge": "Music / Sound",
        "ext": "mp3",
        "type": "audio",
        "filesize_bytes": _estimate_size(None, is_audio=True),
    })

    result_payload = {
        "url": url,
        "webpage_url": info.get("webpage_url") or url,
        "title": info.get("title") or f"{platform} Video",
        "uploader": info.get("uploader") or info.get("channel") or info.get("creator") or platform,
        "description": (info.get("description") or "")[:500],
        "duration": 0 if is_live else int(info.get("duration") or 0),
        "thumbnail": info.get("thumbnail") or "",
        "platform": platform,
        "is_live": is_live,
        "live_options": [60, 120, 300] if is_live else [],
        "no_watermark": platform in ("TikTok", "Instagram", "Pinterest", "Facebook", "X (Twitter)"),
        "options": options,
    }
    _set_cached_inspect(url, result_payload, info)
    return result_payload


def _fetch_media_sync(
    url: str,
    quality: str,
    live_duration_sec: int = 120,
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
) -> dict:
    is_yt = is_youtube_url(url)
    is_tt = is_tiktok_url(url)
    os.makedirs(DOWNLOADS_DIR, exist_ok=True)
    file_token = f"dl_{uuid.uuid4().hex[:10]}"
    is_audio = quality == "audio_mp3"

    cached = _get_cached_inspect(url)
    info = cached[1] if cached else None
    if info is None:
        info = _inspect_tiktok_parallel(url) if is_tt else _run_yt_dlp_with_fallback(
            {"skip_download": True, "writesubtitles": False, "writeautomaticsub": False},
            is_yt,
            lambda ydl: ydl.extract_info(url, download=False),
            source_url=url,
        )
    if info and "entries" in info and info["entries"]:
        info = next((e for e in info["entries"] if e), info)
    if info and info.get("has_drm"):
        raise RuntimeError("This video is DRM-protected and cannot be downloaded.")

    is_live = bool(info and (info.get("is_live") or info.get("live_status") == "is_live"))
    target_ext = ".mp3" if is_audio else ".mp4"
    out_file = os.path.join(DOWNLOADS_DIR, f"{file_token}{target_ext}")

    if isinstance(info, dict) and info.get("_clipz_tiktok_streams"):
        _download_tiktok_public_media(
            info,
            out_file,
            quality=quality,
            start_sec=start_sec,
            end_sec=end_sec,
        )
    elif is_live and info:
        cap_h = 480 if quality == "480p_mp4" else (720 if quality == "720p_mp4" else 1080)
        _capture_bounded_live_stream(
            info,
            out_file,
            duration_sec=live_duration_sec,
            audio_only=is_audio,
            max_height=cap_h,
        )
    else:
        if is_audio:
            out_template = os.path.join(DOWNLOADS_DIR, f"{file_token}.%(ext)s")
            extra_opts: Dict[str, Any] = {
                "format": "bestaudio/best",
                "outtmpl": out_template,
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }],
            }
        else:
            # Prefer pre-muxed single-stream MP4 before split video+audio DASH streams to eliminate unnecessary ffmpeg muxing.
            if quality == "720p_mp4":
                fmt = "best[height<=720][ext=mp4][vcodec!=none][acodec!=none]/best[height<=720][ext=mp4]/bestvideo[height<=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720]/best"
            elif quality == "480p_mp4":
                fmt = "best[height<=480][ext=mp4][vcodec!=none][acodec!=none]/best[height<=480][ext=mp4]/bestvideo[height<=480][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480]/best"
            else:
                fmt = "best[height<=1080][ext=mp4][vcodec!=none][acodec!=none]/best[height<=1080][ext=mp4]/bestvideo[height<=1080][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
            extra_opts = {
                "format": fmt,
                "merge_output_format": "mp4",
                "concurrent_fragment_downloads": 12,
                "outtmpl": out_file,
            }

        if start_sec is not None and end_sec is not None and float(end_sec) > float(start_sec) + 1.0:
            extra_opts["download_ranges"] = download_range_func(None, [(max(0.0, float(start_sec)), float(end_sec))])
            extra_opts["force_keyframes_at_cuts"] = False

        try:
            dl_info = _run_yt_dlp_with_fallback(
                extra_opts,
                is_yt,
                lambda ydl: _download_via_cached_info_or_extract(ydl, info, url),
                source_url=url,
            )
            if dl_info and "entries" in dl_info and dl_info["entries"]:
                dl_info = next((e for e in dl_info["entries"] if e), dl_info)
            if dl_info:
                info = dl_info
        except Exception:
            if is_yt:
                fb_path = download_via_fallback(url, DOWNLOADS_DIR, video_id=extract_youtube_id(url), audio_only=is_audio)
                if fb_path and os.path.exists(fb_path):
                    if fb_path != out_file:
                        os.replace(fb_path, out_file)
                else:
                    raise
            elif is_tt:
                tt_info = _resolve_tiktok_public_api(url)
                if not tt_info:
                    raise
                info = tt_info
                _download_tiktok_public_media(
                    tt_info,
                    out_file,
                    quality=quality,
                    start_sec=start_sec,
                    end_sec=end_sec,
                )
            else:
                raise

    found = _find_downloaded_media_file(out_file, min_bytes=5_000)
    if not found:
        raise RuntimeError("Download finished without producing a readable media file.")

    file_id = os.path.basename(found)
    actual_ext = os.path.splitext(file_id)[1] or target_ext
    title = (info.get("title") or "clipz_video").strip()
    safe_title = re.sub(r"[^a-zA-Z0-9_\-\s]", "", title).strip()
    safe_title = re.sub(r"\s+", "_", safe_title)[:70] or "clipz_video"
    filename = f"{safe_title}{actual_ext}"
    platform = detect_media_platform(url, info.get("extractor_key") or info.get("extractor") or "")

    cdn_url = upload_downloaded_media_to_r2(found, filename)
    if not cdn_url and modal_volume:
        threading.Thread(target=modal_volume.commit, daemon=True).start()

    return {
        "file_id": file_id,
        "filename": filename,
        "cdn_url": cdn_url,
        "size_bytes": os.path.getsize(found),
        "title": title,
        "description": (info.get("description") or "")[:500],
        "uploader": info.get("uploader") or info.get("channel") or "",
        "platform": platform,
        "is_live": is_live,
        "quality": quality,
        "ext": actual_ext.lstrip("."),
    }


@app.post("/api/downloader/inspect")
async def downloader_inspect_api(body: DownloaderInspectRequest, request: Request):
    """Inspect a public video link (TikTok, YouTube, Instagram, Facebook, X, Pinterest, Twitch, Kick) and return metadata + formats."""
    enforce_rate_limit(request, "downloader_inspect", max_requests=20, window_seconds=60)
    url = validate_public_media_url(body.url)
    try:
        return await run_in_threadpool(_inspect_media_sync, url)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(f"Downloader inspect failed for {url}: {exc}")
        msg = _friendly_platform_error(str(exc), is_youtube=is_youtube_url(url))
        if msg != str(exc):
            raise HTTPException(422, msg) from exc
        if "Sign in to confirm" in msg or "bot" in msg.lower():
            raise HTTPException(422, "This platform temporarily limited automated access on this video. Try another link or upload the file directly.") from exc
        if "Private" in msg or "login" in msg.lower():
            raise HTTPException(422, "This video is private or requires login and cannot be downloaded.") from exc
        raise HTTPException(422, f"Could not inspect this video link. Make sure it is a public video URL. ({msg[:180]})") from exc


@app.post("/api/downloader/fetch")
async def downloader_fetch_api(body: DownloaderFetchRequest, request: Request):
    """Download a public video/audio in the requested quality and return a direct attachment URL."""
    enforce_rate_limit(request, "downloader_fetch", max_requests=15, window_seconds=60)
    user_id, _ = await run_in_threadpool(verify_request_user, request, None)
    await run_in_threadpool(enforce_daily_quota, request, "download", user_id, GUEST_DAILY_DOWNLOAD_LIMIT, USER_DAILY_DOWNLOAD_LIMIT)
    maybe_schedule_storage_sweep()
    url = validate_public_media_url(body.url)
    quality = body.quality if body.quality in ("best_mp4", "720p_mp4", "480p_mp4", "audio_mp3") else "best_mp4"
    live_sec = max(20, min(int(body.live_duration_sec or 120), 600))
    base = str(request.base_url).rstrip("/")
    try:
        meta = await run_in_threadpool(_fetch_media_sync, url, quality, live_sec, body.start_sec, body.end_sec)
        from urllib.parse import quote
        cdn = (meta.get("cdn_url") or "").strip()
        meta["download_url"] = cdn or f"{base}/api/downloader/file/{quote(meta['file_id'])}?name={quote(meta['filename'])}"
        return meta
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(f"Downloader fetch failed for {url}: {exc}")
        msg = _friendly_platform_error(str(exc), is_youtube=is_youtube_url(url))
        if msg != str(exc):
            raise HTTPException(422, msg) from exc
        if "Sign in to confirm" in msg or "bot" in msg.lower():
            raise HTTPException(422, "This platform blocked the download request from the server. Try another link.") from exc
        raise HTTPException(422, f"Could not download this video: {msg[:200]}") from exc


_DL_CAPTION_CTX_CACHE: "OrderedDict[str, Tuple[float, Tuple[str, str]]]" = OrderedDict()
_DL_CAPTION_CTX_LOCK = threading.Lock()


def _extract_caption_context_from_media(file_id: str, url: str) -> Tuple[str, str]:
    """Ground AI share captions in actual spoken audio (Whisper) or visual frame (Gemini), cached per media item for instant tone regeneration."""
    cache_key = f"{(file_id or '').strip()}|{(url or '').strip()}"
    now = time.time()
    if cache_key != "|":
        with _DL_CAPTION_CTX_LOCK:
            hit = _DL_CAPTION_CTX_CACHE.get(cache_key)
            if hit and (now - hit[0]) <= 900.0:
                _DL_CAPTION_CTX_CACHE.move_to_end(cache_key)
                return hit[1]
            elif hit:
                del _DL_CAPTION_CTX_CACHE[cache_key]

    spoken_text = ""
    visual_note = ""

    clean_fid = (file_id or "").strip()
    media_path = ""
    if clean_fid and os.path.basename(clean_fid) == clean_fid and ".." not in clean_fid:
        candidate = os.path.join(DOWNLOADS_DIR, clean_fid)
        if os.path.isfile(candidate):
            media_path = candidate

    if media_path:
        ffmpeg_bin = resolve_media_binary("FFMPEG_BINARY", "ffmpeg")
        api_key = (os.getenv("GROQ_API_KEY") or "").strip()
        with tempfile.TemporaryDirectory(prefix="clipz-dlcap-") as tmp_dir:
            audio_slice = os.path.join(tmp_dir, "slice.mp3")
            try:
                sub = subprocess.run(
                    [
                        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", media_path, "-t", "75", "-vn", "-ac", "1", "-ar", "16000",
                        "-c:a", "libmp3lame", "-b:a", "24k", audio_slice,
                    ],
                    capture_output=True, text=True, timeout=20,
                )
                if sub.returncode == 0 and os.path.exists(audio_slice) and os.path.getsize(audio_slice) > 1200 and api_key:
                    client = Groq(api_key=api_key)
                    with open(audio_slice, "rb") as af:
                        tr = client.audio.transcriptions.create(
                            file=("slice.mp3", af),
                            model="whisper-large-v3-turbo",
                            response_format="text",
                        )
                    spoken_text = re.sub(r"\s+", " ", str(tr or "").strip())[:900]
            except Exception as audio_err:
                logger.warning(f"Downloader caption Whisper slice skipped: {audio_err}")

            # If the video is music/visual with fewer than 5 spoken words and Gemini Flash is configured, inspect 1 frame.
            gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
            if len(spoken_text.split()) < 5 and gemini_key and not clean_fid.lower().endswith(".mp3"):
                frame_jpg = os.path.join(tmp_dir, "frame.jpg")
                try:
                    import base64
                    fr = subprocess.run(
                        [
                            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                            "-ss", "2.0", "-i", media_path, "-frames:v", "1",
                            "-vf", "scale=512:-2:flags=fast_bilinear", "-q:v", "6", frame_jpg,
                        ],
                        capture_output=True, text=True, timeout=15,
                    )
                    if fr.returncode == 0 and os.path.exists(frame_jpg):
                        with open(frame_jpg, "rb") as jf:
                            b64 = base64.b64encode(jf.read()).decode("ascii")
                        resp = requests.post(
                            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={gemini_key}",
                            json={
                                "contents": [{
                                    "parts": [
                                        {"text": "In 1-2 short factual sentences, describe literally what is happening visually in this video frame without guessing."},
                                        {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                                    ]
                                }]
                            },
                            timeout=8,
                        )
                        if resp.status_code == 200:
                            cands = resp.json().get("candidates") or []
                            if cands:
                                parts = cands[0].get("content", {}).get("parts") or []
                                if parts:
                                    visual_note = re.sub(r"\s+", " ", str(parts[0].get("text") or "").strip())[:300]
                except Exception as vis_err:
                    logger.warning(f"Downloader caption frame check skipped: {vis_err}")

    if not spoken_text and url and is_youtube_url(url):
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            fut = pool.submit(fetch_youtube_transcript_words, url)
            words = fut.result(timeout=2.5)
            if words:
                spoken_text = " ".join(w["word"] for w in words[:90])
        except Exception:
            spoken_text = ""
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    if cache_key != "|" and (spoken_text or visual_note):
        with _DL_CAPTION_CTX_LOCK:
            _DL_CAPTION_CTX_CACHE[cache_key] = (time.time(), (spoken_text, visual_note))
            _DL_CAPTION_CTX_CACHE.move_to_end(cache_key)
            while len(_DL_CAPTION_CTX_CACHE) > 64:
                _DL_CAPTION_CTX_CACHE.popitem(last=False)

    return spoken_text, visual_note


@app.post("/api/downloader/caption")
async def downloader_caption_api(body: DownloaderCaptionRequest, request: Request):
    """Generate a ready-to-post social caption and hashtags grounded in the actual video audio/content."""
    enforce_rate_limit(request, "downloader_caption", max_requests=25, window_seconds=60)
    title = re.sub(r"\s+", " ", (body.title or "").strip())[:240]
    uploader = re.sub(r"\s+", " ", (body.uploader or "").strip())[:100]
    platform = re.sub(r"\s+", " ", (body.platform or "").strip())[:40]
    description = re.sub(r"\s+", " ", (body.description or "").strip())[:450]
    tone = (body.tone or "punchy").strip()[:40]
    if not title:
        raise HTTPException(400, "Video title is required.")

    transcript_hint, visual_hint = await run_in_threadpool(
        _extract_caption_context_from_media, body.file_id, body.url
    )

    api_key = (os.getenv("GROQ_API_KEY") or "").strip()
    if api_key:
        client = Groq(api_key=api_key)
        prompt = (
            f"Write a short, authentic social media post caption ({tone} tone) and 3-4 clean lowercase hashtags "
            f"for sharing this downloaded video on TikTok, X, and Reels.\n"
            f"CRITICAL RULE: Base the caption on what is ACTUALLY said or shown in the spoken transcript, description, or visual context below. "
            f"Do NOT invent events that aren't in the evidence.\n"
            f"Title: {title}\nCreator: {uploader or 'Unknown'}\nPlatform: {platform or 'Video'}\n"
        )
        if description and description.lower() != title.lower():
            prompt += f"Post description: {description}\n"
        if transcript_hint:
            prompt += f"Spoken dialogue in video: {transcript_hint}\n"
        if visual_hint:
            prompt += f"Visual scene: {visual_hint}\n"
        prompt += (
            'Respond ONLY as valid JSON with keys "caption" (under 180 characters, no inline hashtags) '
            'and "hashtags" (array of 3-4 concise lowercase topic tags such as ["#comedy", "#podcast", "#shorts"]).'
        )
        for model_name in resolve_groq_chat_models(client, env_var="CLIPZ_WRITING_MODEL")[:4]:
            try:
                completion = await run_in_threadpool(
                    lambda mn=model_name: client.chat.completions.create(
                        model=mn,
                        messages=[
                            {"role": "system", "content": "Return compact valid JSON only with no explanation or think tags."},
                            {"role": "user", "content": prompt},
                        ],
                        response_format={"type": "json_object"},
                        temperature=0.6,
                        max_tokens=200,
                    )
                )
                parsed = parse_json_object(completion.choices[0].message.content or "")
                if parsed:
                    cap = re.sub(r"(?:\s+#[A-Za-z0-9_]+)+\s*$", "", str(parsed.get("caption") or "").strip()).strip()
                    tags: List[str] = []
                    for raw_t in (parsed.get("hashtags") or []):
                        clean_t = re.sub(r"[^a-zA-Z0-9_]", "", str(raw_t or "").lstrip("#")).lower()
                        if 2 <= len(clean_t) <= 28 and not re.fullmatch(r"tag\d+", clean_t):
                            tag = f"#{clean_t}"
                            if tag not in tags:
                                tags.append(tag)
                        if len(tags) >= 5:
                            break
                    if not tags:
                        tags = [
                            f"#{w.lower()}"
                            for w in re.findall(r"[a-zA-Z]{4,}", title)
                            if w.lower() not in _STOPWORDS_FOR_TAGS
                        ][:3] or ["#shorts"]
                    if cap:
                        return {
                            "caption": cap,
                            "hashtags": tags,
                            "text": f"{cap}\n\n{' '.join(tags)}".strip(),
                            "ai_generated": True,
                            "model": model_name,
                        }
            except Exception as exc:
                logger.warning(f"Downloader caption model {model_name} fallback: {exc}")

    fallback_tags: List[str] = []
    for w in re.findall(r"[a-zA-Z]{4,}", title):
        lw = w.lower()
        if lw in _STOPWORDS_FOR_TAGS or lw in {"this", "that", "from", "with", "your", "have", "what", "when", "will", "just", "over", "into"}:
            continue
        tag = f"#{lw}"
        if tag not in fallback_tags:
            fallback_tags.append(tag)
        if len(fallback_tags) >= 3:
            break
    if "#shorts" not in fallback_tags:
        fallback_tags.append("#shorts")
    credit = f" (via {uploader})" if uploader else ""
    fallback_caption = f"{title}{credit}".strip()[:220]
    return {
        "caption": fallback_caption,
        "hashtags": fallback_tags,
        "text": f"{fallback_caption}\n\n{' '.join(fallback_tags)}".strip(),
        "ai_generated": False,
    }


@app.get("/api/youtube/search")
async def youtube_search_api(q: str, request: Request, limit: int = 8):
    """Layer 1 YouTube search powered by Monid Free YouTube API (with best-effort ytsearch fallback)."""
    enforce_rate_limit(request, "youtube_search", max_requests=25, window_seconds=60)
    query = re.sub(r"\s+", " ", (q or "").strip())
    if len(query) < 2:
        raise HTTPException(400, "Enter at least 2 characters to search.")
    cap = max(1, min(int(limit or 8), 12))

    if monid_api.is_monid_configured():
        try:
            items = await run_in_threadpool(monid_api.search_youtube, query, cap)
            return {"query": query, "results": items, "provider": "monid", "configured": True}
        except Exception as exc:
            logger.warning(f"Monid YouTube search note: {exc}")

    # Best-effort fallback via yt-dlp ytsearch metadata when MONID_API_KEY is not yet configured
    def _ytsearch_fallback():
        opts = {
            **_yt_dlp_base_opts(is_youtube=True, use_cookies=False),
            "extract_flat": "in_playlist",
            "skip_download": True,
        }
        with socket_guard_scope(enabled=True):
            with yt_dlp.YoutubeDL(opts) as ydl:
                res = ydl.extract_info(f"ytsearch{min(cap + 8, 20)}:{query}", download=False) or {}
        out = []
        for entry in (res.get("entries") or []):
            if not entry:
                continue
            raw_vid = str(entry.get("id") or "").strip()
            raw_url = str(entry.get("url") or "").strip()
            vid = raw_vid if re.fullmatch(r"[0-9A-Za-z_-]{11}", raw_vid) else (extract_youtube_id(raw_url) or "")
            if not vid:
                continue
            u = f"https://www.youtube.com/watch?v={vid}"
            dur = int(entry.get("duration") or 0)
            dur_str = f"{dur // 60}:{dur % 60:02d}" if dur > 0 else ""
            out.append({
                "id": vid,
                "url": u,
                "title": str(entry.get("title") or "YouTube Video"),
                "channel": str(entry.get("uploader") or entry.get("channel") or ""),
                "duration": dur_str,
                "thumbnail": f"https://img.youtube.com/vi/{vid}/hqdefault.jpg",
                "source": "ytsearch",
            })
            if len(out) >= cap:
                break
        return out

    try:
        items = await run_in_threadpool(_ytsearch_fallback)
        return {"query": query, "results": items, "provider": "ytsearch", "configured": monid_api.is_monid_configured()}
    except Exception as exc:
        logger.warning(f"YouTube search fallback failed: {exc}")
        return {
            "query": query,
            "results": [],
            "provider": "none",
            "configured": monid_api.is_monid_configured(),
            "message": "Configure MONID_API_KEY in Modal clipz-secrets for reliable server-side YouTube search & transcripts.",
        }


@app.post("/api/youtube/intelligence")
async def youtube_intelligence_api(body: YouTubeIntelligenceRequest, request: Request):
    """Layer 1 YouTube intelligence: video details + timed transcript + AI highlight preview via Monid."""
    enforce_rate_limit(request, "youtube_intelligence", max_requests=20, window_seconds=60)
    url = validate_public_media_url(body.url)
    if not is_youtube_url(url):
        raise HTTPException(400, "Enter a valid YouTube video URL.")

    details = None
    if monid_api.is_monid_configured():
        try:
            details = await run_in_threadpool(monid_api.get_video_details, url)
        except Exception as exc:
            logger.warning(f"Monid video details note: {exc}")

    words = await run_in_threadpool(fetch_youtube_transcript_words, url)
    preview_clips = []
    if words:
        try:
            chunks = semantic_chunks(words, min_sec=25.0, max_sec=60.0)
            scored = [score(c, min_sec=25.0, max_sec=60.0) for c in chunks]
            top = select(scored, 3)
            preview_clips = [
                {
                    "title": c.title(),
                    "startSec": round(c.start, 1),
                    "endSec": round(c.end, 1),
                    "score": c.score,
                    "excerpt": c.text[:180],
                }
                for c in top
            ]
        except Exception:
            preview_clips = []

    return {
        "url": url,
        "video": details,
        "has_transcript": bool(words),
        "word_count": len(words),
        "suggested_moments": preview_clips,
        "monid_configured": monid_api.is_monid_configured(),
    }


@app.get("/api/downloader/file/{file_id}")
async def serve_downloaded_media(file_id: str, name: Optional[str] = None):
    """Serve a downloaded video/audio file with Content-Disposition: attachment."""
    if os.path.basename(file_id) != file_id or ".." in file_id:
        raise HTTPException(400, "Invalid file identifier.")
    path = os.path.join(DOWNLOADS_DIR, file_id)
    if not os.path.exists(path) and modal_volume:
        try:
            await run_in_threadpool(modal_volume.reload)
        except Exception as ve:
            logger.warning(f"Modal volume reload note before serving download: {ve}")
    if not os.path.exists(path):
        raise HTTPException(404, "Downloaded file has expired or was not found.")
    dl_name = name or file_id
    safe_dl_name = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', dl_name)
    return FileResponse(
        path,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_dl_name}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@app.get("/api/capabilities")
async def capabilities():
    cookie_file = os.getenv("YTDLP_COOKIES_FILE")
    has_cookie_file = bool(cookie_file and os.path.exists(cookie_file))
    proxy_configured = bool((os.getenv("YTDLP_PROXY") or "").strip() and (os.getenv("YTDLP_PROXY") or "").strip().lower() != "dummy")
    fb_provider = active_fallback_provider()
    youtube_auth_configured = bool(os.getenv("YTDLP_COOKIES_CONTENT") or proxy_configured or has_cookie_file or fb_provider != "none")
    youtube_server_enabled = bool(proxy_configured or fb_provider != "none")
    return {
        "upload_enabled": True,
        "youtube_link_import_enabled": True,
        "youtube_auth_configured": youtube_auth_configured,
        "youtube_server_enabled": youtube_server_enabled,
        "youtube_fallback_provider": fb_provider,
        "monid_enabled": monid_api.is_monid_configured(),
        "curl_cffi_enabled": _has_curl_cffi(),
        "live_capture_enabled": True,
        "android_app_url": "https://studio.claimspilot.online/clipz-android.apk",
        "youtube_message": (
            "YouTube links work directly on the server and in the Android app."
            if youtube_server_enabled
            else "YouTube links run free in the Clipz Android app (on your phone's IP). On the web, upload the video file or paste TikTok, Instagram, X, Facebook, Twitch, or Kick links."
        ),
    }
@app.get("/health")
def health():
    try:
        disk_free_mb = round(shutil.disk_usage(RAW_UPLOADS_DIR if os.path.exists(RAW_UPLOADS_DIR) else ".").free / (1024 * 1024), 1)
    except Exception:
        disk_free_mb = None
    return {
        "status": "ok",
        "architecture": "Groq Whisper-Turbo + Llama-3 + Monid + Cloudflare R2 + Supabase",
        "build_id": os.getenv("BUILD_ID", "development"),
        "r2_enabled": bool(R2_ENDPOINT_URL and R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY and R2_PUBLIC_BASE_URL),
        "supabase_enabled": bool(supabase),
        "groq_enabled": bool((os.getenv("GROQ_API_KEY") or "").strip()),
        "monid_enabled": monid_api.is_monid_configured(),
        "curl_cffi_enabled": _has_curl_cffi(),
        "live_capture_enabled": True,
        "dnn_face_detector_ready": bool(
            os.path.isfile("/opt/clipz_models/deploy.prototxt")
            and os.path.isfile("/opt/clipz_models/res10_300x300_ssd_iter_140000_fp16.caffemodel")
        ),
        "editor_skill_loaded": bool(load_editor_skill_prompt().strip()),
        "parallel_render_workers": bool(modal_render_worker_fn),
        "youtube_fallback_provider": active_fallback_provider(),
        "youtube_proxy_configured": bool((os.getenv("YTDLP_PROXY") or "").strip() and (os.getenv("YTDLP_PROXY") or "").strip().lower() != "dummy"),
        "pot_provider_enabled": _pot_server_alive(),
        "disk_free_mb": disk_free_mb,
        "quotas": {
            "guest_daily_clips": GUEST_DAILY_CLIP_LIMIT,
            "user_daily_clips": USER_DAILY_CLIP_LIMIT,
            "guest_daily_downloads": GUEST_DAILY_DOWNLOAD_LIMIT,
            "user_daily_downloads": USER_DAILY_DOWNLOAD_LIMIT,
            "guest_daily_minutes": FREE_GUEST_DAILY_MINUTES,
            "user_daily_minutes": FREE_USER_DAILY_MINUTES,
        },
    }

@app.get("/")
def root():
    return {"api": "POST /api/process, POST /api/jobs/create, GET /api/jobs/status/{job_id}", "health": "GET /health"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", 8000)))
