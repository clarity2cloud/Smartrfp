"""
Token blacklist for logout / session revocation.

Stores (jti or session_id, expiry_timestamp) entries. A revoked token is
rejected by the auth middleware until its natural expiry passes.

Backend:
  - Redis (shared across replicas) when available — this is the correct backend
    for any multi-instance / Kubernetes deployment, because a token revoked on
    one pod is then revoked on ALL pods. Each entry is stored with a TTL equal
    to the token's remaining lifetime, so Redis expires it automatically.
  - In-memory dict fallback when Redis is unreachable (e.g. local dev). This is
    per-process and cleared on restart, which is acceptable because expired
    tokens are already invalid and the access-token window is short (30 min).

The public API (revoke / is_revoked / blacklist_size) is backend-agnostic so
callers never change.
"""

import threading
import time
from typing import Dict

from app.core import redis_client
from app.utils.logger import logger

_KEY_PREFIX = "smartrfp:blacklist:"

# In-memory fallback store: {token_key: expiry_unix_timestamp}
_lock = threading.Lock()
_blacklist: Dict[str, float] = {}


def _redis_key(token_key: str) -> str:
    return f"{_KEY_PREFIX}{token_key}"


def revoke(token_key: str, expires_at: float) -> None:
    """Add a token identifier (jti or session_id) to the blacklist."""
    if not token_key:
        return

    ttl = int(expires_at - time.time())
    if ttl <= 0:
        # Already expired — nothing to revoke.
        return

    r = redis_client.client()
    if r is not None:
        try:
            r.set(_redis_key(token_key), "1", ex=ttl)
            return
        except Exception as exc:
            logger.warning("Blacklist Redis write failed ({}); using memory", str(exc)[:100])

    with _lock:
        _blacklist[token_key] = expires_at
        _sweep_expired()


def is_revoked(token_key: str) -> bool:
    """Return True if the token has been explicitly revoked."""
    if not token_key:
        return False

    r = redis_client.client()
    if r is not None:
        try:
            return bool(r.exists(_redis_key(token_key)))
        except Exception as exc:
            logger.warning("Blacklist Redis read failed ({}); using memory", str(exc)[:100])

    with _lock:
        exp = _blacklist.get(token_key)
        if exp is None:
            return False
        if time.time() > exp:
            # Token has naturally expired; clean up.
            del _blacklist[token_key]
            return False
        return True


def _sweep_expired() -> None:
    """Remove entries whose natural expiry has passed (called under lock)."""
    now = time.time()
    expired_keys = [k for k, exp in _blacklist.items() if now > exp]
    for k in expired_keys:
        del _blacklist[k]


def blacklist_size() -> int:
    """Approximate number of currently-revoked tokens (best effort)."""
    r = redis_client.client()
    if r is not None:
        try:
            return sum(1 for _ in r.scan_iter(match=f"{_KEY_PREFIX}*", count=500))
        except Exception:
            pass
    with _lock:
        return len(_blacklist)
