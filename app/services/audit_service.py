"""
Security audit log — a durable, append-only trail of sensitive actions.

This is distinct from the credit/billing log (which records spend) and the HTTP
access log (which records traffic). The audit log answers compliance/SOC-2
questions: WHO did WHAT to WHICH resource, WHEN, from WHERE, and whether it
SUCCEEDED or was DENIED.

Covered actions (callers decide what to log): exports, deletions, role changes,
admin operations, answer generation, and access denials.

Guarantees:
  - FAIL-OPEN: a logging failure (e.g. the collection doesn't exist yet, or the
    DB is briefly unreachable) is swallowed and never breaks the user's request.
  - NON-BLOCKING: the async `log()` runs the DB write in a worker thread so it
    doesn't add latency to the request path.

Appwrite collection `audit_logs` (string attrs unless noted):
  actor_user_id, actor_email, tenant_id, action, resource_type, resource_id,
  status, ip, request_id, metadata (JSON string), created_at (datetime).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import settings
from app.utils.logger import logger

# Standardised action names (use these constants, not free strings).
ACTION_ANSWER_GENERATE = "answer.generate"
ACTION_ANSWER_BATCH_GENERATE = "answer.batch_generate"
ACTION_EXPORT = "rfp.export"
ACTION_RFP_DELETE = "rfp.delete"
ACTION_QUESTION_DELETE = "question.delete"
ACTION_ANSWER_DELETE = "answer.delete"
ACTION_KB_DELETE = "knowledge_base.delete"
ACTION_ROLE_CHANGE = "user.role_change"
ACTION_ACCESS_DENIED = "access.denied"
ACTION_PROMPT_INJECTION = "security.prompt_injection_detected"

STATUS_SUCCESS = "success"
STATUS_DENIED = "denied"
STATUS_ERROR = "error"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write(entry: Dict[str, Any]) -> None:
    """Synchronous DB write. Raises on failure (callers swallow)."""
    # Imported lazily so a DB import problem can't break module import.
    from app.core.database import supabase

    # metadata must be a JSON string for the Appwrite string attribute.
    meta = entry.get("metadata")
    if meta is not None and not isinstance(meta, str):
        entry["metadata"] = json.dumps(meta, default=str)[:8000]

    supabase.table(settings.AUDIT_LOG_COLLECTION).insert(entry).execute()


def _build_entry(
    *,
    action: str,
    status: str,
    actor: Optional[Dict[str, Any]],
    resource_type: str,
    resource_id: str,
    ip: str,
    request_id: str,
    metadata: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    actor = actor or {}
    return {
        "actor_user_id": str(actor.get("user_id") or actor.get("id") or ""),
        "actor_email": str(actor.get("email") or ""),
        "tenant_id": str(actor.get("tenant_id") or ""),
        "action": action,
        "resource_type": resource_type or "",
        "resource_id": str(resource_id or ""),
        "status": status,
        "ip": ip or "",
        "request_id": request_id or "",
        "metadata": metadata or {},
        "created_at": _utc_now(),
    }


async def log(
    action: str,
    *,
    actor: Optional[Dict[str, Any]] = None,
    resource_type: str = "",
    resource_id: str = "",
    status: str = STATUS_SUCCESS,
    request=None,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Record an audit event (async, non-blocking, fail-open).

    `actor` is the authenticated user dict from require_auth. `request` is the
    FastAPI Request (used to capture client IP and request id) — optional.
    """
    if not getattr(settings, "AUDIT_LOG_ENABLED", True):
        return

    ip, request_id = _request_meta(request)
    entry = _build_entry(
        action=action,
        status=status,
        actor=actor,
        resource_type=resource_type,
        resource_id=resource_id,
        ip=ip,
        request_id=request_id,
        metadata=metadata,
    )
    try:
        await asyncio.to_thread(_write, entry)
    except Exception as exc:
        logger.warning("Audit log write failed (action={}): {}", action, str(exc)[:160])


def log_sync(
    action: str,
    *,
    actor: Optional[Dict[str, Any]] = None,
    resource_type: str = "",
    resource_id: str = "",
    status: str = STATUS_SUCCESS,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Synchronous variant for non-async contexts (e.g. the worker). Fail-open."""
    if not getattr(settings, "AUDIT_LOG_ENABLED", True):
        return
    entry = _build_entry(
        action=action,
        status=status,
        actor=actor,
        resource_type=resource_type,
        resource_id=resource_id,
        ip="",
        request_id="",
        metadata=metadata,
    )
    try:
        _write(entry)
    except Exception as exc:
        logger.warning("Audit log write failed (action={}): {}", action, str(exc)[:160])


def _request_meta(request) -> tuple:
    """Extract (client_ip, request_id) from a FastAPI Request, best-effort."""
    if request is None:
        return "", ""
    try:
        # Honour X-Forwarded-For (first hop) when behind a proxy/ingress.
        xff = request.headers.get("x-forwarded-for", "")
        ip = xff.split(",")[0].strip() if xff else (request.client.host if request.client else "")
        request_id = request.headers.get("x-request-id", "")
        return ip, request_id
    except Exception:
        return "", ""
