"""
Semantic answer cache — reuse a prior answer for a near-identical question.

Exact-match caching (app/core/cache.py) only helps byte-identical inputs. RFP
questions recur with trivial wording changes ("Describe your data security
practices" vs "Please describe your data-security practices"). This cache embeds
the question and reuses a cached answer when cosine similarity to a prior
question (same organization + tone) is >= SEMANTIC_CACHE_THRESHOLD.

The threshold is deliberately high (default 0.97) so an answer is only reused for
a genuinely near-duplicate question — never a materially different one, which
would be dangerous for a compliance-bearing tool.

Store: in-process, per (org, tone), bounded ring buffer with TTL. Process-local
by design — a cache miss after a restart just regenerates. Cosine via numpy.
All operations fail-open.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np

from app.config import settings
from app.utils.logger import logger

_lock = threading.Lock()
# {(org_id, tone): deque[ (expiry_ts, np.ndarray unit-norm, answer_result dict) ]}
_store: Dict[Tuple[str, str], Deque[tuple]] = defaultdict(deque)


def _enabled() -> bool:
    return bool(getattr(settings, "SEMANTIC_CACHE_ENABLED", True))


def _unit(vec: List[float]) -> Optional[np.ndarray]:
    try:
        v = np.asarray(vec, dtype=np.float32)
        n = float(np.linalg.norm(v))
        if n == 0:
            return None
        return v / n
    except Exception:
        return None


def _prune(bucket: Deque[tuple], now: float, max_len: int) -> None:
    while bucket and bucket[0][0] < now:  # drop expired (oldest first)
        bucket.popleft()
    while len(bucket) > max_len:  # enforce ceiling
        bucket.popleft()


def lookup(org_id: str, tone: str, embedding: List[float]) -> Optional[Dict[str, Any]]:
    """Return a cached answer_result for a near-identical question, or None."""
    if not _enabled() or not org_id or not embedding:
        return None
    qv = _unit(embedding)
    if qv is None:
        return None

    threshold = float(getattr(settings, "SEMANTIC_CACHE_THRESHOLD", 0.97))
    now = time.time()
    key = (str(org_id), str(tone or "standard"))
    try:
        with _lock:
            bucket = _store.get(key)
            if not bucket:
                return None
            _prune(bucket, now, int(getattr(settings, "SEMANTIC_CACHE_MAX_PER_ORG", 300)))
            best_sim, best_ans = 0.0, None
            for _exp, vec, ans in bucket:
                sim = float(np.dot(qv, vec))
                if sim > best_sim:
                    best_sim, best_ans = sim, ans
            if best_ans is not None and best_sim >= threshold:
                return dict(best_ans)
    except Exception as exc:
        logger.debug("semantic_cache lookup failed: {}", str(exc)[:100])
    return None


def store(org_id: str, tone: str, embedding: List[float], answer_result: Dict[str, Any]) -> None:
    """Cache an answer_result keyed by its question embedding. Fail-open."""
    if not _enabled() or not org_id or not embedding or not isinstance(answer_result, dict):
        return
    qv = _unit(embedding)
    if qv is None:
        return
    ttl = int(getattr(settings, "SEMANTIC_CACHE_TTL_SECONDS", 86400))
    max_len = int(getattr(settings, "SEMANTIC_CACHE_MAX_PER_ORG", 300))
    now = time.time()
    key = (str(org_id), str(tone or "standard"))
    # Strip request-specific fields so reuse doesn't carry stale ids/latency.
    cached = {
        k: v
        for k, v in answer_result.items()
        if k not in {"question_id", "rfp_id", "question_text", "answer_id", "generated_at", "latency_ms", "cached"}
    }
    try:
        with _lock:
            bucket = _store[key]
            bucket.append((now + ttl, qv, cached))
            _prune(bucket, now, max_len)
    except Exception as exc:
        logger.debug("semantic_cache store failed: {}", str(exc)[:100])
