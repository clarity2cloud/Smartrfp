"""
Exact-match response cache with graceful degradation.

Purpose: avoid paying for duplicate NVIDIA NIM calls. RFP work is highly
repetitive — the same boilerplate questions ("Describe your data-security
practices") recur across bids, and re-indexing re-embeds identical text. Caching
the LLM answer and the embedding for identical inputs cuts cost and latency.

This is an EXACT-match cache (keyed by a hash of the full input), not a semantic
cache. It is deliberately conservative: a cache hit only occurs for byte-identical
inputs, so a cached answer can never be served for a materially different question.

Backend:
  - Redis (shared across replicas) when available.
  - In-memory LRU fallback otherwise (per-process, bounded by
    CACHE_MEMORY_MAX_ENTRIES).

Values are JSON-serialised. Anything not JSON-serialisable is simply not cached.
All operations fail-open: a cache error never propagates to the caller.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from typing import Any, Optional

from app.config import settings
from app.core import redis_client
from app.utils.logger import logger

_KEY_PREFIX = "smartrfp:cache:"

# In-memory fallback: OrderedDict acts as an LRU; value = (expiry_ts, json_str)
_mem_lock = threading.Lock()
_mem: "OrderedDict[str, tuple]" = OrderedDict()


def _enabled() -> bool:
    return bool(getattr(settings, "LLM_CACHE_ENABLED", True))


def make_key(namespace: str, *parts: Any) -> str:
    """
    Build a stable cache key from a namespace and arbitrary parts.

    Parts are JSON-encoded (sorted keys) then hashed, so long prompts/embeddings
    inputs collapse to a fixed-length key and ordering is deterministic.
    """
    h = hashlib.sha256()
    for p in parts:
        if not isinstance(p, (str, bytes)):
            p = json.dumps(p, sort_keys=True, default=str)
        if isinstance(p, str):
            p = p.encode("utf-8")
        h.update(p)
        h.update(b"\x1f")  # unit separator between parts
    return f"{_KEY_PREFIX}{namespace}:{h.hexdigest()}"


def get(key: str) -> Optional[Any]:
    """Return the cached value for `key`, or None on miss/error."""
    if not _enabled():
        return None

    r = redis_client.client()
    if r is not None:
        try:
            raw = r.get(key)
            return json.loads(raw) if raw is not None else None
        except Exception as exc:
            logger.debug("Cache get (redis) failed: {}", str(exc)[:100])
            return None

    now = time.time()
    with _mem_lock:
        entry = _mem.get(key)
        if entry is None:
            return None
        expiry, raw = entry
        if expiry and now > expiry:
            _mem.pop(key, None)
            return None
        _mem.move_to_end(key)  # mark as recently used
        try:
            return json.loads(raw)
        except Exception:
            return None


def set(key: str, value: Any, ttl_seconds: int) -> None:
    """Cache `value` under `key` for `ttl_seconds`. Fail-open."""
    if not _enabled():
        return

    try:
        raw = json.dumps(value, default=str)
    except (TypeError, ValueError):
        return  # not serialisable — silently skip

    r = redis_client.client()
    if r is not None:
        try:
            r.set(key, raw, ex=max(1, int(ttl_seconds)))
        except Exception as exc:
            logger.debug("Cache set (redis) failed: {}", str(exc)[:100])
        return

    expiry = time.time() + max(1, int(ttl_seconds))
    max_entries = max(100, int(getattr(settings, "CACHE_MEMORY_MAX_ENTRIES", 2000)))
    with _mem_lock:
        _mem[key] = (expiry, raw)
        _mem.move_to_end(key)
        # Evict oldest entries beyond the ceiling.
        while len(_mem) > max_entries:
            _mem.popitem(last=False)
