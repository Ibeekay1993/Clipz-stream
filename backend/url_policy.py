"""Strict URL validation for server-side media proxying.

Only the configured Supabase project host may be fetched by the clip download
proxy. This prevents the endpoint from becoming an arbitrary SSRF proxy.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit
from typing import Callable, Iterable


class UnsafeDownloadURL(ValueError):
    """Raised when a download URL is not a permitted public storage URL."""


def _configured_hostname(supabase_url: str | None) -> str:
    if not supabase_url:
        raise UnsafeDownloadURL("Supabase storage is not configured.")

    try:
        parsed = urlsplit(supabase_url)
        port = parsed.port
    except ValueError as exc:
        raise UnsafeDownloadURL("Supabase storage configuration is invalid.") from exc

    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise UnsafeDownloadURL("Supabase storage must use a valid HTTPS origin.")
    if port not in (None, 443):
        raise UnsafeDownloadURL("Non-standard storage ports are not permitted.")
    return parsed.hostname.rstrip(".").lower()


def validate_storage_download_url(
    raw_url: str,
    supabase_url: str | None,
    resolver: Callable[..., Iterable] = socket.getaddrinfo,
) -> str:
    """Validate a Supabase Storage URL and reject private/non-public DNS targets.

    Redirects must be disabled by the HTTP caller. A redirect target is a new
    URL and must never be followed without independently validating it.
    """
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise UnsafeDownloadURL("Invalid download URL.") from exc

    if parsed.scheme != "https" or not parsed.hostname:
        raise UnsafeDownloadURL("Only HTTPS storage URLs are supported.")
    if parsed.username or parsed.password or parsed.fragment:
        raise UnsafeDownloadURL("Credentials and fragments are not permitted in download URLs.")
    if port not in (None, 443):
        raise UnsafeDownloadURL("Non-standard download ports are not permitted.")

    host = parsed.hostname.rstrip(".").lower()
    expected_host = _configured_hostname(supabase_url)
    if host != expected_host:
        raise UnsafeDownloadURL("Only files hosted by the configured Supabase project can be proxied.")

    try:
        records = resolver(host, port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeDownloadURL("Could not verify the storage host.") from exc

    addresses = {record[4][0] for record in records if record and len(record) > 4}
    if not addresses:
        raise UnsafeDownloadURL("Storage host did not resolve to an IP address.")

    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise UnsafeDownloadURL("Storage host resolved to an invalid IP address.") from exc
        if not ip.is_global:
            raise UnsafeDownloadURL("Storage host resolved to a non-public IP address.")

    return urlunsplit(("https", host, parsed.path or "/", parsed.query, ""))
