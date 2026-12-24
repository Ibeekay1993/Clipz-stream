"""Dual-engine direct video publishing for Clipz (Native OAuth + Unified Relay APIs).

Supports:
  1. Native OAuth 2.0 (free, zero middleware cost):
       - X (Twitter): OAuth 2.0 PKCE + chunked video upload + POST /2/tweets
       - TikTok: OAuth 2.0 + Content Posting API (PULL_FROM_URL directly from R2)
       - YouTube Shorts: Google OAuth 2.0 + Resumable Videos API upload (#Shorts)
  2. Unified Relay APIs (optional scale-out when outgrowing native quotas or app audits):
       - Ayrshare (AYRSHARE_API_KEY)
       - Upload-Post (UPLOAD_POST_API_KEY)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

import requests
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

try:
    from backend.ssrf_guard import socket_guard_scope, validate_public_http_url
except ImportError:
    from ssrf_guard import socket_guard_scope, validate_public_http_url

logger = logging.getLogger("clipz_social_publish")
router = APIRouter(prefix="/api/publish", tags=["social-publish"])

SUPPORTED_PLATFORMS = ("x", "tiktok", "youtube", "instagram", "linkedin")
NATIVE_OAUTH_PLATFORMS = ("x", "tiktok", "youtube")
DEFAULT_FRONTEND_URL = os.getenv("CLIPZ_FRONTEND_URL", "https://studio.claimspilot.online").rstrip("/")
DEFAULT_BACKEND_URL = os.getenv(
    "CLIPZ_BACKEND_URL",
    "https://ibeekay1993--clipz-stream-fastapi-app.modal.run",
).rstrip("/")


# ---------------------------------------------------------------------------
# Request / Response Models
# ---------------------------------------------------------------------------

class PublishVideoRequest(BaseModel):
    platform: str = Field(..., min_length=1, max_length=24)
    video_url: str = Field(..., min_length=8, max_length=2048)
    title: str = Field(default="", max_length=150)
    caption: str = Field(default="", max_length=2200)
    provider: str = Field(default="auto", max_length=24)  # auto | native | ayrshare | upload_post
    privacy: str = Field(default="public", max_length=24)  # public | unlisted | private


class SchedulePublishRequest(BaseModel):
    platform: str = Field(..., min_length=1, max_length=24)
    video_url: str = Field(..., min_length=8, max_length=2048)
    scheduled_for: str = Field(..., min_length=10, max_length=64)
    title: str = Field(default="", max_length=150)
    caption: str = Field(default="", max_length=2200)
    provider: str = Field(default="auto", max_length=24)
    privacy: str = Field(default="public", max_length=24)


class OAuthStartRequest(BaseModel):
    platform: str = Field(..., min_length=1, max_length=24)
    return_to: str = Field(default="/workspace/?view=connections", max_length=256)


_SCHED_LOCK = threading.Lock()
_SCHED_STORAGE_DIR = os.getenv("CLIPZ_STORAGE_DIR") or ("/root/storage" if os.path.exists("/root/storage") else tempfile.gettempdir())
SCHEDULED_POSTS_FILE = os.path.join(_SCHED_STORAGE_DIR, "scheduled_posts.json")
_modal_volume_ref = None


def set_modal_volume(vol) -> None:
    global _modal_volume_ref
    _modal_volume_ref = vol


def _parse_iso_utc(raw_ts: str) -> datetime:
    cleaned = str(raw_ts or "").strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _load_scheduled_posts(reload_volume: bool = False) -> List[Dict[str, Any]]:
    if reload_volume and _modal_volume_ref:
        try:
            _modal_volume_ref.reload()
        except Exception:
            pass
    if not os.path.exists(SCHEDULED_POSTS_FILE):
        return []
    try:
        with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception as exc:
        logger.warning("Could not read scheduled posts queue: %s", exc)
        return []


def _save_scheduled_posts(items: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(SCHEDULED_POSTS_FILE) or ".", exist_ok=True)
    # Keep up to 250 most recent scheduled/executed items to bound disk cleanly.
    trimmed = sorted(items, key=lambda x: str(x.get("scheduled_for") or ""), reverse=True)[:250]
    tmp = SCHEDULED_POSTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(trimmed, f)
    os.replace(tmp, SCHEDULED_POSTS_FILE)
    if _modal_volume_ref:
        try:
            _modal_volume_ref.commit()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Security Helpers (JWT Verification, HMAC State, SSRF Guard)
# ---------------------------------------------------------------------------

def _supabase_env() -> Tuple[str, str]:
    url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY") or "").strip()
    return url, key


def _authenticated_user(request: Request) -> Dict[str, Any]:
    supabase_url, supabase_key = _supabase_env()
    auth = request.headers.get("authorization", "")
    if not supabase_url or not supabase_key:
        raise HTTPException(503, "Supabase authentication is not configured.")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Sign in to connect social accounts and publish videos.")
    token = auth.split(" ", 1)[1].strip()
    try:
        resp = requests.get(
            f"{supabase_url}/auth/v1/user",
            headers={"apikey": supabase_key, "Authorization": f"Bearer {token}"},
            timeout=12,
        )
    except requests.RequestException:
        raise HTTPException(503, "Could not verify your session. Try again.")
    if resp.status_code != 200:
        raise HTTPException(401, "Your session has expired. Please sign in again.")
    data = resp.json()
    if not data.get("id"):
        raise HTTPException(401, "Invalid user session.")
    return data


def _state_secret() -> bytes:
    secret = (
        os.getenv("OAUTH_STATE_SECRET")
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_KEY")
        or "clipz-dev-oauth-state-secret"
    )
    return secret.encode("utf-8")


def sign_oauth_state(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_state_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_oauth_state(state: str, max_age_seconds: int = 600) -> Dict[str, Any]:
    if not state or "." not in state:
        raise HTTPException(400, "Invalid OAuth state.")
    b64, sig = state.rsplit(".", 1)
    expected = hmac.new(_state_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(400, "OAuth state signature verification failed.")
    padded = b64 + "=" * (-len(b64) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        raise HTTPException(400, "Malformed OAuth state.")
    issued_at = float(payload.get("ts", 0))
    if time.time() - issued_at > max_age_seconds:
        raise HTTPException(400, "OAuth sign-in expired. Please click Connect again.")
    return payload


def _pkce_pair() -> Tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def validate_publish_video_url(video_url: str) -> str:
    """Allow only public HTTPS video URLs (strictly enforces SSRF & DNS protections)."""
    cleaned = (video_url or "").strip()
    if urlsplit(cleaned).scheme != "https":
        raise HTTPException(400, "Video URL must be a valid HTTPS link.")
    try:
        return validate_public_http_url(cleaned, allow_dns_failure=False)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _safe_return_path(return_to: str) -> str:
    path = (return_to or "/workspace/?view=connections").strip()
    if not path.startswith("/") or path.startswith("//"):
        return "/workspace/?view=connections"
    return path


# ---------------------------------------------------------------------------
# Provider Configuration Discovery
# ---------------------------------------------------------------------------

def get_provider_capabilities() -> Dict[str, Any]:
    native = {
        "x": bool((os.getenv("X_CLIENT_ID") or "").strip() and (os.getenv("X_CLIENT_SECRET") or "").strip()),
        "tiktok": bool((os.getenv("TIKTOK_CLIENT_KEY") or "").strip() and (os.getenv("TIKTOK_CLIENT_SECRET") or "").strip()),
        "youtube": bool((os.getenv("YOUTUBE_CLIENT_ID") or "").strip() and (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip()),
        "instagram": False,
        "linkedin": False,
    }
    unified = {
        "ayrshare": bool((os.getenv("AYRSHARE_API_KEY") or "").strip()),
        "upload_post": bool((os.getenv("UPLOAD_POST_API_KEY") or "").strip()),
    }
    return {
        "native": native,
        "unified": unified,
        "any_unified": any(unified.values()),
        "callback_urls": {
            "x": f"{DEFAULT_BACKEND_URL}/api/publish/oauth/x/callback",
            "tiktok": f"{DEFAULT_BACKEND_URL}/api/publish/oauth/tiktok/callback",
            "youtube": f"{DEFAULT_BACKEND_URL}/api/publish/oauth/youtube/callback",
        },
    }


def resolve_publish_engine(
    platform: str,
    requested_provider: str,
    has_native_connection: bool,
    capabilities: Dict[str, Any],
) -> str:
    """Select the publishing engine: native (free) first in auto mode, falling back to unified relay if configured."""
    req = (requested_provider or "auto").strip().lower()
    if req not in {"auto", "native", "ayrshare", "upload_post"}:
        raise HTTPException(422, f"Unsupported provider: {requested_provider}")

    if req == "native":
        if not has_native_connection:
            raise HTTPException(
                400,
                f"Your {platform.upper()} account is not connected yet. Connect it in Workspace -> Connections first.",
            )
        return "native"

    if req == "ayrshare":
        if not capabilities["unified"]["ayrshare"]:
            raise HTTPException(
                503,
                "Ayrshare unified publishing is not configured yet. Add AYRSHARE_API_KEY to Modal clipz-secrets.",
            )
        return "ayrshare"

    if req == "upload_post":
        if not capabilities["unified"]["upload_post"]:
            raise HTTPException(
                503,
                "Upload-Post unified publishing is not configured yet. Add UPLOAD_POST_API_KEY to Modal clipz-secrets.",
            )
        return "upload_post"

    # Auto mode: prefer free Native OAuth when user is connected, else Unified Relay if configured.
    if has_native_connection:
        return "native"
    if capabilities["unified"]["ayrshare"]:
        return "ayrshare"
    if capabilities["unified"]["upload_post"]:
        return "upload_post"

    if capabilities["native"].get(platform):
        raise HTTPException(
            400,
            f"Connect your {platform.upper()} account in Workspace -> Connections to publish directly for free.",
        )
    raise HTTPException(
        503,
        f"{platform.upper()} publishing is ready to activate: add native {platform.upper()} OAuth keys "
        "(free) or AYRSHARE_API_KEY / UPLOAD_POST_API_KEY (unified relay) to Modal clipz-secrets.",
    )


# ---------------------------------------------------------------------------
# Supabase Persistence Helpers (REST API — works with service role or key)
# ---------------------------------------------------------------------------

def _sb_headers() -> Dict[str, str]:
    _, key = _supabase_env()
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _db_get_connections(user_id: str) -> List[Dict[str, Any]]:
    sb_url, sb_key = _supabase_env()
    if not sb_url or not sb_key:
        return []
    try:
        resp = requests.get(
            f"{sb_url}/rest/v1/clipz_social_connections",
            headers=_sb_headers(),
            params={"user_id": f"eq.{user_id}", "select": "*"},
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json() or []
    except Exception as e:
        logger.warning("Failed to fetch social connections: %s", e)
    return []


def _db_get_connection(user_id: str, platform: str) -> Optional[Dict[str, Any]]:
    for row in _db_get_connections(user_id):
        if row.get("platform") == platform:
            return row
    return None


def _db_upsert_connection(row: Dict[str, Any]) -> None:
    sb_url, sb_key = _supabase_env()
    if not sb_url or not sb_key:
        raise HTTPException(503, "Supabase database is not configured.")
    headers = {**_sb_headers(), "Prefer": "resolution=merge-duplicates,return=representation"}
    resp = requests.post(
        f"{sb_url}/rest/v1/clipz_social_connections?on_conflict=user_id,platform",
        headers=headers,
        json=row,
        timeout=12,
    )
    if resp.status_code not in (200, 201):
        logger.error("Supabase upsert social connection failed (%s): %s", resp.status_code, resp.text[:300])
        raise HTTPException(
            502,
            "Could not save social connection. Make sure supabase_social_publishing.sql has been run in Supabase.",
        )


def _db_delete_connection(user_id: str, platform: str) -> None:
    sb_url, sb_key = _supabase_env()
    if not sb_url or not sb_key:
        return
    requests.delete(
        f"{sb_url}/rest/v1/clipz_social_connections",
        headers=_sb_headers(),
        params={"user_id": f"eq.{user_id}", "platform": f"eq.{platform}"},
        timeout=10,
    )


def _db_log_publish_job(job: Dict[str, Any]) -> None:
    sb_url, sb_key = _supabase_env()
    if not sb_url or not sb_key:
        return
    try:
        requests.post(
            f"{sb_url}/rest/v1/clipz_publish_jobs",
            headers=_sb_headers(),
            json=job,
            timeout=10,
        )
    except Exception as e:
        logger.warning("Could not log publish job: %s", e)


def _db_get_publish_history(user_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    sb_url, sb_key = _supabase_env()
    if not sb_url or not sb_key:
        return []
    try:
        resp = requests.get(
            f"{sb_url}/rest/v1/clipz_publish_jobs",
            headers=_sb_headers(),
            params={
                "user_id": f"eq.{user_id}",
                "select": "id,platform,provider,clip_url,title,caption,status,external_post_id,external_post_url,error_message,created_at",
                "order": "created_at.desc",
                "limit": str(limit),
            },
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json() or []
    except Exception as e:
        logger.warning("Failed to load publish history: %s", e)
    return []


# ---------------------------------------------------------------------------
# OAuth Token Refresh Helpers
# ---------------------------------------------------------------------------

def _is_expiring(expires_at_iso: Optional[str]) -> bool:
    if not expires_at_iso:
        return False
    try:
        dt = datetime.fromisoformat(expires_at_iso.replace("Z", "+00:00"))
        return dt <= datetime.now(timezone.utc) + timedelta(minutes=2)
    except Exception:
        return False


def _refresh_native_token_if_needed(conn: Dict[str, Any]) -> str:
    access_token = conn["access_token"]
    refresh_token = conn.get("refresh_token")
    platform = conn["platform"]
    if not refresh_token or not _is_expiring(conn.get("token_expires_at")):
        return access_token

    new_access = None
    new_refresh = refresh_token
    expires_in = 3600

    if platform == "x":
        cid = (os.getenv("X_CLIENT_ID") or "").strip()
        csec = (os.getenv("X_CLIENT_SECRET") or "").strip()
        resp = requests.post(
            "https://api.x.com/2/oauth2/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": cid},
            auth=(cid, csec),
            timeout=15,
        )
        if resp.status_code == 200:
            d = resp.json()
            new_access = d.get("access_token")
            new_refresh = d.get("refresh_token", refresh_token)
            expires_in = int(d.get("expires_in", 7200))

    elif platform == "tiktok":
        resp = requests.post(
            "https://open.tiktokapis.com/v2/oauth/token/",
            data={
                "client_key": (os.getenv("TIKTOK_CLIENT_KEY") or "").strip(),
                "client_secret": (os.getenv("TIKTOK_CLIENT_SECRET") or "").strip(),
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=15,
        )
        if resp.status_code == 200:
            d = resp.json()
            new_access = d.get("access_token")
            new_refresh = d.get("refresh_token", refresh_token)
            expires_in = int(d.get("expires_in", 86400))

    elif platform == "youtube":
        resp = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": (os.getenv("YOUTUBE_CLIENT_ID") or "").strip(),
                "client_secret": (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip(),
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=15,
        )
        if resp.status_code == 200:
            d = resp.json()
            new_access = d.get("access_token")
            expires_in = int(d.get("expires_in", 3600))

    if new_access:
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
        _db_upsert_connection({
            "user_id": conn["user_id"],
            "platform": platform,
            "provider": "native",
            "account_id": conn.get("account_id"),
            "account_handle": conn.get("account_handle"),
            "account_name": conn.get("account_name"),
            "access_token": new_access,
            "refresh_token": new_refresh,
            "token_expires_at": expires_at,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        return new_access
    return access_token


# ---------------------------------------------------------------------------
# Direct Video Publishers (Native & Unified Relay)
# ---------------------------------------------------------------------------

def _download_temp_mp4(video_url: str) -> str:
    safe_url = validate_publish_video_url(video_url)
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
    tmp.close()
    total = 0
    max_bytes = 250 * 1024 * 1024  # 250 MB safety cap
    try:
        with socket_guard_scope(enabled=True):
            with requests.get(safe_url, stream=True, timeout=60, allow_redirects=False) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    raise HTTPException(400, "Video URL redirects are not permitted during direct publishing.")
                if r.status_code != 200:
                    raise HTTPException(502, f"Could not fetch clip MP4 (HTTP {r.status_code}).")
                with open(tmp.name, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise HTTPException(413, "Clip exceeds 250 MB direct-upload limit.")
                        f.write(chunk)
        return tmp.name
    except Exception:
        try:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
        except OSError:
            pass
        raise


def _publish_native_x(conn: Dict[str, Any], video_url: str, caption: str) -> Dict[str, Any]:
    token = _refresh_native_token_if_needed(conn)
    headers = {"Authorization": f"Bearer {token}"}
    local_path = _download_temp_mp4(video_url)
    try:
        file_size = os.path.getsize(local_path)
        upload_url = "https://api.x.com/2/media/upload"

        # 1. INIT
        init_r = requests.post(
            upload_url,
            headers=headers,
            data={
                "command": "INIT",
                "total_bytes": str(file_size),
                "media_type": "video/mp4",
                "media_category": "tweet_video",
            },
            timeout=30,
        )
        if init_r.status_code not in (200, 201, 202):
            raise HTTPException(502, f"X media INIT failed ({init_r.status_code}): {init_r.text[:220]}")
        media_id = (init_r.json().get("data") or init_r.json()).get("id") or init_r.json().get("media_id_string")
        if not media_id:
            raise HTTPException(502, "X media INIT did not return a media_id.")

        # 2. APPEND (4 MB chunks)
        chunk_size = 4 * 1024 * 1024
        segment_index = 0
        with open(local_path, "rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                app_r = requests.post(
                    upload_url,
                    headers=headers,
                    data={"command": "APPEND", "media_id": str(media_id), "segment_index": str(segment_index)},
                    files={"media": ("clip.mp4", chunk, "video/mp4")},
                    timeout=60,
                )
                if app_r.status_code not in (200, 201, 202, 204):
                    raise HTTPException(502, f"X media APPEND failed ({app_r.status_code}): {app_r.text[:200]}")
                segment_index += 1

        # 3. FINALIZE
        fin_r = requests.post(
            upload_url,
            headers=headers,
            data={"command": "FINALIZE", "media_id": str(media_id)},
            timeout=30,
        )
        if fin_r.status_code not in (200, 201, 202):
            raise HTTPException(502, f"X media FINALIZE failed ({fin_r.status_code}): {fin_r.text[:200]}")

        fin_data = fin_r.json().get("data") or fin_r.json()
        proc = fin_data.get("processing_info")
        waited = 0
        while proc and proc.get("state") in ("pending", "in_progress") and waited < 90:
            delay = min(int(proc.get("check_after_secs", 3)), 10)
            time.sleep(delay)
            waited += delay
            st_r = requests.get(
                upload_url,
                headers=headers,
                params={"command": "STATUS", "media_id": str(media_id)},
                timeout=20,
            )
            if st_r.status_code != 200:
                break
            st_data = st_r.json().get("data") or st_r.json()
            proc = st_data.get("processing_info")
            if proc and proc.get("state") == "failed":
                err_msg = (proc.get("error") or {}).get("message", "Video processing failed on X.")
                raise HTTPException(502, f"X rejected video: {err_msg}")

        # 4. Create Tweet with attached MP4 media_id
        tweet_text = (caption or "").strip()[:280]
        tweet_r = requests.post(
            "https://api.x.com/2/tweets",
            headers={**headers, "Content-Type": "application/json"},
            json={"text": tweet_text, "media": {"media_ids": [str(media_id)]}},
            timeout=30,
        )
        if tweet_r.status_code not in (200, 201):
            raise HTTPException(502, f"X post creation failed ({tweet_r.status_code}): {tweet_r.text[:240]}")
        tweet_id = (tweet_r.json().get("data") or {}).get("id")
        return {
            "status": "published",
            "external_post_id": tweet_id,
            "external_post_url": f"https://x.com/i/status/{tweet_id}" if tweet_id else None,
            "message": "Video uploaded and published directly to X.",
        }
    finally:
        if os.path.exists(local_path):
            try:
                os.unlink(local_path)
            except OSError:
                pass


def _publish_native_tiktok(conn: Dict[str, Any], video_url: str, caption: str, privacy: str) -> Dict[str, Any]:
    token = _refresh_native_token_if_needed(conn)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"}
    privacy_map = {
        "public": "PUBLIC_TO_EVERYONE",
        "unlisted": "MUTUAL_FOLLOW_FRIENDS",
        "private": "SELF_ONLY",
    }
    direct_payload = {
        "post_info": {
            "title": (caption or "New clip from Clipz")[:2200],
            "privacy_level": privacy_map.get(privacy, "PUBLIC_TO_EVERYONE"),
            "disable_duet": False,
            "disable_comment": False,
            "disable_stitch": False,
        },
        "source_info": {
            "source": "PULL_FROM_URL",
            "video_url": video_url,
        },
    }
    resp = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        headers=headers,
        json=direct_payload,
        timeout=30,
    )
    if resp.status_code == 200 and (resp.json().get("error") or {}).get("code") == "ok":
        pub_id = (resp.json().get("data") or {}).get("publish_id")
        return {
            "status": "published",
            "external_post_id": pub_id,
            "external_post_url": "https://www.tiktok.com/",
            "message": "Video sent directly to TikTok via R2 PULL_FROM_URL.",
        }

    # Automatic fallback to TikTok Inbox/Drafts (works before TikTok direct-post app audit completes)
    inbox_resp = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/",
        headers=headers,
        json={"source_info": {"source": "PULL_FROM_URL", "video_url": video_url}},
        timeout=30,
    )
    if inbox_resp.status_code == 200 and (inbox_resp.json().get("error") or {}).get("code") == "ok":
        pub_id = (inbox_resp.json().get("data") or {}).get("publish_id")
        return {
            "status": "inbox",
            "external_post_id": pub_id,
            "external_post_url": "https://www.tiktok.com/",
            "message": "Video delivered to your TikTok Inbox/Drafts — open TikTok to tap Post.",
        }

    err = (resp.json().get("error") or {}).get("message") if resp.headers.get("content-type", "").startswith("application/json") else resp.text[:220]
    raise HTTPException(502, f"TikTok publish failed: {err}")


def _publish_native_youtube(conn: Dict[str, Any], video_url: str, title: str, caption: str, privacy: str) -> Dict[str, Any]:
    token = _refresh_native_token_if_needed(conn)
    local_path = _download_temp_mp4(video_url)
    try:
        file_size = os.path.getsize(local_path)
        short_title = (title or caption or "Clipz Short").strip()[:92]
        if "#shorts" not in short_title.lower():
            short_title = f"{short_title} #Shorts"[:100]
        metadata = {
            "snippet": {
                "title": short_title,
                "description": (caption or short_title)[:4800],
                "categoryId": "22",
            },
            "status": {
                "privacyStatus": privacy if privacy in {"public", "unlisted", "private"} else "public",
                "selfDeclaredMadeForKids": False,
            },
        }
        init_r = requests.post(
            "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(file_size),
                "X-Upload-Content-Type": "video/mp4",
            },
            json=metadata,
            timeout=30,
        )
        if init_r.status_code not in (200, 201) or not init_r.headers.get("location"):
            raise HTTPException(502, f"YouTube upload init failed ({init_r.status_code}): {init_r.text[:220]}")

        upload_uri = init_r.headers["location"]
        with open(local_path, "rb") as f:
            put_r = requests.put(
                upload_uri,
                headers={"Content-Type": "video/mp4", "Content-Length": str(file_size)},
                data=f,
                timeout=180,
            )
        if put_r.status_code not in (200, 201):
            raise HTTPException(502, f"YouTube video upload failed ({put_r.status_code}): {put_r.text[:220]}")
        video_id = put_r.json().get("id")
        return {
            "status": "published",
            "external_post_id": video_id,
            "external_post_url": f"https://youtube.com/shorts/{video_id}" if video_id else None,
            "message": "Video uploaded directly to YouTube Shorts.",
        }
    finally:
        if os.path.exists(local_path):
            try:
                os.unlink(local_path)
            except OSError:
                pass


def _publish_via_ayrshare(platform: str, video_url: str, title: str, caption: str) -> Dict[str, Any]:
    api_key = (os.getenv("AYRSHARE_API_KEY") or "").strip()
    if not api_key:
        raise HTTPException(503, "AYRSHARE_API_KEY is not configured.")
    platform_map = {
        "x": "twitter",
        "tiktok": "tiktok",
        "youtube": "youtube",
        "instagram": "instagram",
        "linkedin": "linkedin",
    }
    target = platform_map.get(platform)
    if not target:
        raise HTTPException(422, f"Ayrshare does not support platform: {platform}")
    payload: Dict[str, Any] = {
        "post": (caption or title or "New clip from Clipz").strip(),
        "platforms": [target],
        "mediaUrls": [video_url],
        "isVideo": True,
    }
    if target == "youtube":
        payload["youTubeOptions"] = {"title": (title or caption or "Clipz Short")[:100], "shorts": True, "visibility": "public"}
    if target == "instagram":
        payload["instagramOptions"] = {"reels": True, "shareReelsFeed": True}

    resp = requests.post(
        "https://api.ayrshare.com/api/post",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=90,
    )
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text[:300]}
    if resp.status_code not in (200, 201) or data.get("status") == "error":
        raise HTTPException(502, f"Ayrshare publish failed: {data.get('message') or data}")
    post_ids = data.get("postIds") or []
    first = post_ids[0] if post_ids else {}
    return {
        "status": "published",
        "external_post_id": first.get("id") or data.get("id"),
        "external_post_url": first.get("postUrl"),
        "message": f"Video published to {platform.upper()} via Ayrshare Unified API.",
    }


def _publish_via_upload_post(user_id: str, platform: str, video_url: str, title: str, caption: str) -> Dict[str, Any]:
    api_key = (os.getenv("UPLOAD_POST_API_KEY") or "").strip()
    if not api_key:
        raise HTTPException(503, "UPLOAD_POST_API_KEY is not configured.")
    profile_user = (os.getenv("UPLOAD_POST_USER") or user_id).strip()
    resp = requests.post(
        "https://api.upload-post.com/api/upload",
        headers={"Authorization": f"Apikey {api_key}"},
        data={
            "user": profile_user,
            "title": (title or caption or "Clipz video")[:150],
            "description": (caption or title or "")[:2200],
            "platform[]": platform,
            "video": video_url,
        },
        timeout=90,
    )
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text[:300]}
    if resp.status_code not in (200, 201) or data.get("success") is False:
        raise HTTPException(502, f"Upload-Post publish failed: {data.get('message') or data}")
    return {
        "status": "published",
        "external_post_id": str(data.get("job_id") or data.get("id") or ""),
        "external_post_url": data.get("url"),
        "message": f"Video published to {platform.upper()} via Upload-Post Unified API.",
    }


# ---------------------------------------------------------------------------
# FastAPI Routes
# ---------------------------------------------------------------------------

@router.get("/status")
async def publish_status(request: Request):
    """Return configured publishing engines (Native + Unified) and the current user's connected accounts."""
    caps = get_provider_capabilities()
    connections: List[Dict[str, Any]] = []
    authenticated = False
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            user = await run_in_threadpool(_authenticated_user, request)
            authenticated = True
            rows = await run_in_threadpool(_db_get_connections, user["id"])
            for r in rows:
                connections.append({
                    "platform": r.get("platform"),
                    "provider": r.get("provider", "native"),
                    "account_handle": r.get("account_handle"),
                    "account_name": r.get("account_name"),
                    "connected": True,
                    "updated_at": r.get("updated_at"),
                })
        except HTTPException:
            authenticated = False
    return {
        "authenticated": authenticated,
        "capabilities": caps,
        "connections": connections,
    }


@router.post("/oauth/start")
async def start_oauth(body: OAuthStartRequest, request: Request):
    """Generate a signed OAuth 2.0 authorization URL for X, TikTok, or YouTube Shorts."""
    user = await run_in_threadpool(_authenticated_user, request)
    platform = body.platform.strip().lower()
    if platform not in NATIVE_OAUTH_PLATFORMS:
        raise HTTPException(422, f"Native OAuth supports: {', '.join(NATIVE_OAUTH_PLATFORMS)}.")

    caps = get_provider_capabilities()
    if not caps["native"].get(platform):
        env_hint = {
            "x": "X_CLIENT_ID and X_CLIENT_SECRET",
            "tiktok": "TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET",
            "youtube": "YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET",
        }[platform]
        raise HTTPException(
            503,
            f"Native {platform.upper()} OAuth is not configured yet. Add {env_hint} to Modal clipz-secrets.",
        )

    verifier, challenge = _pkce_pair()
    state = sign_oauth_state({
        "uid": user["id"],
        "p": platform,
        "v": verifier,
        "ret": _safe_return_path(body.return_to),
        "ts": int(time.time()),
    })
    callback = caps["callback_urls"][platform]

    if platform == "x":
        params = {
            "response_type": "code",
            "client_id": (os.getenv("X_CLIENT_ID") or "").strip(),
            "redirect_uri": callback,
            "scope": "tweet.read tweet.write users.read media.write offline.access",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        auth_url = f"https://twitter.com/i/oauth2/authorize?{urlencode(params)}"
    elif platform == "tiktok":
        params = {
            "client_key": (os.getenv("TIKTOK_CLIENT_KEY") or "").strip(),
            "response_type": "code",
            "scope": "user.info.basic,video.upload,video.publish",
            "redirect_uri": callback,
            "state": state,
        }
        auth_url = f"https://www.tiktok.com/v2/auth/authorize/?{urlencode(params)}"
    else:  # youtube
        params = {
            "client_id": (os.getenv("YOUTUBE_CLIENT_ID") or "").strip(),
            "redirect_uri": callback,
            "response_type": "code",
            "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly",
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"

    return {"auth_url": auth_url, "platform": platform}


@router.get("/oauth/{platform}/callback")
async def oauth_callback(
    platform: str,
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
):
    platform = platform.strip().lower()
    if error or not code or not state:
        return RedirectResponse(f"{DEFAULT_FRONTEND_URL}/workspace/?view=connections&oauth_error={error or 'cancelled'}")

    payload = verify_oauth_state(state)
    if payload.get("p") != platform:
        raise HTTPException(400, "OAuth platform mismatch.")

    user_id = payload["uid"]
    verifier = payload["v"]
    return_path = _safe_return_path(payload.get("ret", "/workspace/?view=connections"))
    callback = f"{DEFAULT_BACKEND_URL}/api/publish/oauth/{platform}/callback"

    def _exchange_and_store() -> None:
        access_token = ""
        refresh_token = None
        expires_in = 3600
        account_id = None
        account_handle = None
        account_name = None

        if platform == "x":
            cid = (os.getenv("X_CLIENT_ID") or "").strip()
            csec = (os.getenv("X_CLIENT_SECRET") or "").strip()
            r = requests.post(
                "https://api.x.com/2/oauth2/token",
                data={
                    "code": code,
                    "grant_type": "authorization_code",
                    "client_id": cid,
                    "redirect_uri": callback,
                    "code_verifier": verifier,
                },
                auth=(cid, csec),
                timeout=20,
            )
            if r.status_code != 200:
                raise HTTPException(502, f"X token exchange failed: {r.text[:200]}")
            d = r.json()
            access_token = d["access_token"]
            refresh_token = d.get("refresh_token")
            expires_in = int(d.get("expires_in", 7200))
            me = requests.get("https://api.x.com/2/users/me", headers={"Authorization": f"Bearer {access_token}"}, timeout=15)
            if me.status_code == 200:
                u = me.json().get("data") or {}
                account_id = u.get("id")
                account_handle = f"@{u['username']}" if u.get("username") else None
                account_name = u.get("name")

        elif platform == "tiktok":
            r = requests.post(
                "https://open.tiktokapis.com/v2/oauth/token/",
                data={
                    "client_key": (os.getenv("TIKTOK_CLIENT_KEY") or "").strip(),
                    "client_secret": (os.getenv("TIKTOK_CLIENT_SECRET") or "").strip(),
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": callback,
                },
                timeout=20,
            )
            if r.status_code != 200 or not r.json().get("access_token"):
                raise HTTPException(502, f"TikTok token exchange failed: {r.text[:200]}")
            d = r.json()
            access_token = d["access_token"]
            refresh_token = d.get("refresh_token")
            expires_in = int(d.get("expires_in", 86400))
            account_id = d.get("open_id")
            me = requests.get(
                "https://open.tiktokapis.com/v2/user/info/?fields=open_id,display_name,username",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=15,
            )
            if me.status_code == 200:
                u = (me.json().get("data") or {}).get("user") or {}
                account_name = u.get("display_name")
                account_handle = f"@{u['username']}" if u.get("username") else account_name

        elif platform == "youtube":
            r = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": (os.getenv("YOUTUBE_CLIENT_ID") or "").strip(),
                    "client_secret": (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip(),
                    "redirect_uri": callback,
                    "grant_type": "authorization_code",
                },
                timeout=20,
            )
            if r.status_code != 200 or not r.json().get("access_token"):
                raise HTTPException(502, f"YouTube token exchange failed: {r.text[:200]}")
            d = r.json()
            access_token = d["access_token"]
            refresh_token = d.get("refresh_token")
            expires_in = int(d.get("expires_in", 3600))
            me = requests.get(
                "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=15,
            )
            if me.status_code == 200:
                items = me.json().get("items") or []
                if items:
                    account_id = items[0].get("id")
                    snippet = items[0].get("snippet") or {}
                    account_name = snippet.get("title")
                    account_handle = snippet.get("customUrl") or account_name

        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
        _db_upsert_connection({
            "user_id": user_id,
            "platform": platform,
            "provider": "native",
            "account_id": account_id,
            "account_handle": account_handle,
            "account_name": account_name,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_expires_at": expires_at,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })

    await run_in_threadpool(_exchange_and_store)
    sep = "&" if "?" in return_path else "?"
    return RedirectResponse(f"{DEFAULT_FRONTEND_URL}{return_path}{sep}connected={platform}")


@router.delete("/connections/{platform}")
async def disconnect_platform(platform: str, request: Request):
    user = await run_in_threadpool(_authenticated_user, request)
    platform = platform.strip().lower()
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(422, "Unsupported platform.")
    await run_in_threadpool(_db_delete_connection, user["id"], platform)
    return {"disconnected": platform}


@router.get("/history")
async def publish_history(request: Request):
    user = await run_in_threadpool(_authenticated_user, request)
    rows = await run_in_threadpool(_db_get_publish_history, user["id"])
    return {"history": rows}


def _execute_publish_sync(
    user_id: str,
    platform: str,
    video_url: str,
    title: str,
    caption: str,
    provider: str = "auto",
    privacy: str = "public",
) -> Dict[str, Any]:
    """Shared synchronous social publish execution path used by both direct POST and scheduler."""
    caps = get_provider_capabilities()
    conn = _db_get_connection(user_id, platform)
    engine = resolve_publish_engine(platform, provider, bool(conn), caps)
    try:
        if engine == "native":
            assert conn is not None
            if platform == "x":
                result = _publish_native_x(conn, video_url, caption or title)
            elif platform == "tiktok":
                result = _publish_native_tiktok(conn, video_url, caption or title, privacy)
            elif platform == "youtube":
                result = _publish_native_youtube(conn, video_url, title, caption, privacy)
            else:
                raise HTTPException(422, f"Native OAuth is not available for {platform}; use Unified API.")
        elif engine == "ayrshare":
            result = _publish_via_ayrshare(platform, video_url, title, caption)
        else:
            result = _publish_via_upload_post(user_id, platform, video_url, title, caption)

        _db_log_publish_job({
            "user_id": user_id,
            "platform": platform,
            "provider": engine,
            "clip_url": video_url,
            "title": title[:150],
            "caption": caption[:2200],
            "status": result.get("status", "published"),
            "external_post_id": result.get("external_post_id"),
            "external_post_url": result.get("external_post_url"),
        })
        return {"ok": True, "platform": platform, "provider": engine, **result}
    except HTTPException as exc:
        _db_log_publish_job({
            "user_id": user_id,
            "platform": platform,
            "provider": engine,
            "clip_url": video_url,
            "title": title[:150],
            "caption": caption[:2200],
            "status": "failed",
            "error_message": str(exc.detail)[:500],
        })
        raise


def process_due_scheduled_posts() -> int:
    """Dispatch any due scheduled social posts (invoked every 15m by Modal scheduler)."""
    now_utc = datetime.now(timezone.utc)
    processed = 0
    with _SCHED_LOCK:
        items = _load_scheduled_posts(reload_volume=True)
        changed = False
        for item in items:
            if item.get("status") != "scheduled":
                continue
            try:
                due_dt = _parse_iso_utc(item.get("scheduled_for", ""))
            except Exception:
                item["status"] = "failed"
                item["error_message"] = "Invalid schedule timestamp."
                changed = True
                continue
            if due_dt > now_utc:
                continue
            processed += 1
            changed = True
            try:
                res = _execute_publish_sync(
                    item["user_id"],
                    item["platform"],
                    item["video_url"],
                    item.get("title") or "",
                    item.get("caption") or "",
                    item.get("provider") or "auto",
                    item.get("privacy") or "public",
                )
                item["status"] = res.get("status", "published")
                item["external_post_url"] = res.get("external_post_url")
                item["message"] = res.get("message")
                item["executed_at"] = now_utc.isoformat()
            except HTTPException as exc:
                item["status"] = "failed"
                item["error_message"] = str(exc.detail)[:300]
                item["executed_at"] = now_utc.isoformat()
            except Exception as exc:
                item["status"] = "failed"
                item["error_message"] = str(exc)[:300]
                item["executed_at"] = now_utc.isoformat()
        if changed:
            _save_scheduled_posts(items)
    return processed


@router.get("/scheduled")
async def list_scheduled_posts(request: Request):
    user = await run_in_threadpool(_authenticated_user, request)
    def _load():
        with _SCHED_LOCK:
            items = _load_scheduled_posts(reload_volume=True)
        mine = [x for x in items if x.get("user_id") == user["id"]]
        mine.sort(key=lambda x: str(x.get("scheduled_for") or ""))
        return mine
    rows = await run_in_threadpool(_load)
    return {"scheduled": rows}


@router.post("/schedule")
async def schedule_video_post(body: SchedulePublishRequest, request: Request):
    """Queue a clip for scheduled auto-publishing at a future UTC timestamp."""
    user = await run_in_threadpool(_authenticated_user, request)
    platform = body.platform.strip().lower()
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(422, f"Unsupported platform: {body.platform}")
    video_url = await run_in_threadpool(validate_publish_video_url, body.video_url)
    try:
        dt = _parse_iso_utc(body.scheduled_for)
    except Exception:
        raise HTTPException(400, "Invalid scheduled_for date/time. Expected ISO-8601 timestamp.")
    now_utc = datetime.now(timezone.utc)
    if dt < now_utc - timedelta(minutes=2):
        raise HTTPException(400, "Pick a future date and time to schedule a post.")

    sched_id = f"sched_{secrets.token_hex(6)}"
    entry = {
        "id": sched_id,
        "user_id": user["id"],
        "platform": platform,
        "video_url": video_url,
        "title": body.title[:150],
        "caption": body.caption[:2200],
        "provider": body.provider or "auto",
        "privacy": body.privacy or "public",
        "scheduled_for": dt.isoformat(),
        "status": "scheduled",
        "created_at": now_utc.isoformat(),
    }

    def _enqueue():
        with _SCHED_LOCK:
            items = _load_scheduled_posts(reload_volume=True)
            items.append(entry)
            _save_scheduled_posts(items)
        caps = get_provider_capabilities()
        conn = _db_get_connection(user["id"], platform)
        ready = bool(conn or caps["any_unified"])
        _db_log_publish_job({
            "user_id": user["id"],
            "platform": platform,
            "provider": "native" if conn else ("ayrshare" if caps["unified"]["ayrshare"] else "upload_post"),
            "clip_url": video_url,
            "title": body.title[:150],
            "caption": body.caption[:2200],
            "status": "queued",
            "error_message": f"Scheduled for {dt.isoformat()}",
        })
        return ready

    ready = await run_in_threadpool(_enqueue)
    return {"ok": True, "job": entry, "ready_to_auto_post": ready}


@router.delete("/scheduled/{schedule_id}")
async def cancel_scheduled_post(schedule_id: str, request: Request):
    user = await run_in_threadpool(_authenticated_user, request)
    def _delete():
        with _SCHED_LOCK:
            items = _load_scheduled_posts(reload_volume=True)
            before = len(items)
            kept = [x for x in items if not (x.get("id") == schedule_id and x.get("user_id") == user["id"])]
            if len(kept) == before:
                return False
            _save_scheduled_posts(kept)
            return True
    removed = await run_in_threadpool(_delete)
    if not removed:
        raise HTTPException(404, "Scheduled post not found.")
    return {"cancelled": schedule_id}


@router.post("/video")
async def publish_video(body: PublishVideoRequest, request: Request):
    """Upload and publish the actual MP4 video directly to the chosen social platform."""
    user = await run_in_threadpool(_authenticated_user, request)
    platform = body.platform.strip().lower()
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(422, f"Unsupported platform: {body.platform}")

    video_url = await run_in_threadpool(validate_publish_video_url, body.video_url)
    return await run_in_threadpool(
        _execute_publish_sync,
        user["id"],
        platform,
        video_url,
        body.title,
        body.caption,
        body.provider,
        body.privacy,
    )
