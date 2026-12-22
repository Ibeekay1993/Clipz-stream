"""Clean-room SSRF & DNS-rebinding protection for Clipz media ingestion.

Two defensive layers (inspired by MeTube's url_guard design, MIT-clean):
  1. Ingress validation (`validate_public_http_url`) before passing a URL to yt-dlp.
  2. Connect-time `socket.getaddrinfo` guard (`socket_guard_scope`) scoped to the
     active worker thread so 302 redirects and derived media segment URLs cannot
     resolve to loopback, link-local, metadata (169.254.169.254), or RFC1918 IPs.
"""
from __future__ import annotations

import contextlib
import ipaddress
import socket
import threading
from urllib.parse import urlsplit

_ORIG_GETADDRINFO = socket.getaddrinfo
_TLS = threading.local()
_PATCH_LOCK = threading.Lock()
_PATCHED = False

_BLOCKED_HOST_LITERALS = frozenset({
    "localhost",
    "0.0.0.0",
    "::",
    "metadata.google.internal",
    "metadata",
})


def is_public_ip(raw_ip: str) -> bool:
    """Return True only when raw_ip is a globally routable unicast address."""
    try:
        cleaned = str(raw_ip or "").split("%", 1)[0].strip()
        ip_obj = ipaddress.ip_address(cleaned)
        if getattr(ip_obj, "ipv4_mapped", None) is not None:
            ip_obj = ip_obj.ipv4_mapped
        return bool(
            ip_obj.is_global
            and not ip_obj.is_private
            and not ip_obj.is_loopback
            and not ip_obj.is_link_local
            and not ip_obj.is_multicast
            and not ip_obj.is_reserved
            and not ip_obj.is_unspecified
        )
    except ValueError:
        return False


def validate_public_http_url(raw_url: str, *, allow_dns_failure: bool = True) -> str:
    """Validate that raw_url is a public http/https URL safe for server fetching."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("Please provide a video link.")
    cleaned = raw_url.strip()
    if len(cleaned) > 2048:
        raise ValueError("Video link is too long.")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// video links are supported.")
    if parsed.username or parsed.password:
        raise ValueError("Links with embedded credentials are not allowed.")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        not host
        or host in _BLOCKED_HOST_LITERALS
        or host.endswith((".local", ".internal", ".localhost", ".arpa"))
    ):
        raise ValueError("Private or internal network addresses cannot be fetched.")

    try:
        ip_obj = ipaddress.ip_address(host.split("%", 1)[0])
        if not is_public_ip(str(ip_obj)):
            raise ValueError("Private or internal IP addresses cannot be fetched.")
        return cleaned
    except ValueError as exc:
        if "cannot be fetched" in str(exc):
            raise

    try:
        infos = _ORIG_GETADDRINFO(host, None, type=socket.SOCK_STREAM)
        if infos and not all(is_public_ip(info[4][0]) for info in infos):
            raise ValueError("This link resolves to a private network address and cannot be fetched.")
    except OSError:
        if not allow_dns_failure:
            raise ValueError("Could not resolve the link host safely.")

    return cleaned


def _guarded_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    infos = _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
    if getattr(_TLS, "active", False):
        h_norm = str(host or "").strip().lower().rstrip(".")
        # Allow local bgutil POT provider connections intentionally targeting 127.0.0.1:4416
        is_local_pot = h_norm in ("127.0.0.1", "localhost", "::1") and str(port) == "4416"
        if not is_local_pot:
            for info in infos:
                addr = info[4][0]
                if not is_public_ip(addr):
                    raise OSError(f"Blocked connection to non-public address ({addr}).")
    return infos


def _ensure_patched() -> None:
    global _PATCHED
    if _PATCHED:
        return
    with _PATCH_LOCK:
        if not _PATCHED:
            socket.getaddrinfo = _guarded_getaddrinfo
            _PATCHED = True


@contextlib.contextmanager
def socket_guard_scope(enabled: bool = True):
    """Enforce public-IP-only DNS resolution for the current thread while active."""
    if not enabled:
        yield
        return
    _ensure_patched()
    prev = getattr(_TLS, "active", False)
    _TLS.active = True
    try:
        yield
    finally:
        _TLS.active = prev
