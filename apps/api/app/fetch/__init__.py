"""Guarded URL fetching: the SSRF boundary for user-supplied article URLs."""

from __future__ import annotations

from .fetcher import USER_AGENT, FetchLimits, FetchResult, clear_robots_cache, fetch_url
from .url_guard import CheckedUrl, FetchError, Resolver, check_url, default_resolver, is_public_ip

__all__ = [
    "USER_AGENT",
    "CheckedUrl",
    "FetchError",
    "FetchLimits",
    "FetchResult",
    "Resolver",
    "check_url",
    "clear_robots_cache",
    "default_resolver",
    "fetch_url",
    "is_public_ip",
]
