"""
Shared Redis accessor with graceful degradation.

Several subsystems (token blacklist, rate limiting, response cache) benefit from
a shared Redis instance in a multi-replica deployment. In local development —
and any environment where Redis is unreachable — every caller MUST keep working
via an in-memory fallback. This module centralises connection handling and
availability detection so callers never have to special-case a dead Redis.

Design:
  - One lazily-created client, shared process-wide.
  - `is_available()` pings Redis at most once per cooldown window. If the ping
    fails, Redis is marked unavailable for COOLDOWN_SECONDS so we don't hammer a
    dead server on every request. The next call after the cooldown retries.
  - `client()` returns a live client or None. Callers fall back when it's None.

Nothing here ever raises to the caller — degradation is silent-but-logged.
"""

from __future__ import annotations

import threading
import time
from typing import Optional

from app.config import settings
from app.utils.logger import logger

# Re-check a dead Redis at most this often (seconds).
COOLDOWN_SECONDS = 30.0

_lock = threading.Lock()
_client = None  # redis.Redis | None
_available: Optional[bool] = None  # None = never checked
_last_check: float = 0.0


def _redis_enabled() -> bool:
    """Master switch — set REDIS_ENABLED=false to force the in-memory path."""
    return bool(getattr(settings, "REDIS_ENABLED", True))


def _build_client():
    """Create a Redis client. Returns None if the redis package is missing."""
    try:
        from redis import Redis
    except ImportError:
        logger.warning("redis package not installed; using in-memory fallbacks")
        return None

    url = getattr(settings, "REDIS_URL", "") or ""
    if not url:
        return None

    return Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=2,  # fail fast in dev when nothing is listening
        socket_timeout=2,
        health_check_interval=30,
        retry_on_timeout=True,
    )


def client():
    """
    Return a live Redis client, or None when Redis is unavailable/disabled.

    Callers must treat None as "fall back to local behaviour".
    """
    if not is_available():
        return None
    return _client


def is_available() -> bool:
    """
    True if Redis is reachable. Pings at most once per COOLDOWN_SECONDS so a dead
    Redis doesn't add a connection attempt to every request.
    """
    global _client, _available, _last_check

    if not _redis_enabled():
        return False

    now = time.monotonic()
    with _lock:
        # Use cached verdict while inside the cooldown window.
        if _available is not None and (now - _last_check) < COOLDOWN_SECONDS:
            return _available

        _last_check = now
        try:
            if _client is None:
                _client = _build_client()
            if _client is None:
                _available = False
                return False
            _client.ping()
            if _available is not True:
                logger.info("Redis connected — using shared Redis backend")
            _available = True
        except Exception as exc:
            if _available is not False:
                logger.warning("Redis unavailable ({}); using in-memory fallback", str(exc)[:120])
            _available = False
            # Drop the dead client so the next attempt reconnects cleanly.
            try:
                if _client is not None:
                    _client.close()
            except Exception:
                pass
            _client = None
        return _available


def reset() -> None:
    """Force the next call to re-evaluate availability (used in tests)."""
    global _client, _available, _last_check
    with _lock:
        try:
            if _client is not None:
                _client.close()
        except Exception:
            pass
        _client = None
        _available = None
        _last_check = 0.0
