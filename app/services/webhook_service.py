"""
Outbound webhooks — push notifications for long-running job completion.

RFP parsing and batch answer generation are asynchronous. Without webhooks a
client must poll GET /rfps/{id}/status, which is wasteful at scale. This service
lets each organization register endpoint URLs and receive a signed POST when an
event fires.

Events:
  rfp.parsed              — RFP parsing finished (questions extracted)
  rfp.parse_failed        — RFP parsing failed
  answer.batch_completed  — batch answer generation finished
  answer.batch_failed     — batch answer generation failed

Delivery:
  - Payload is JSON; the raw body is HMAC-SHA256 signed with the endpoint's
    secret and sent in the configured signature header so receivers can verify
    authenticity.
  - Up to WEBHOOK_MAX_ATTEMPTS attempts with exponential backoff.
  - FAIL-OPEN: delivery problems are logged, never raised into the job/request.

Appwrite collection `webhook_endpoints` (string attrs unless noted):
  organization_id, url, secret, events (JSON string array), active (bool),
  description, created_by, created_at (datetime).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

import httpx

from app.config import settings
from app.core.database import supabase
from app.utils.json_helpers import parse_json_safely
from app.utils.logger import logger

EVENT_RFP_PARSED = "rfp.parsed"
EVENT_RFP_PARSE_FAILED = "rfp.parse_failed"
EVENT_BATCH_COMPLETED = "answer.batch_completed"
EVENT_BATCH_FAILED = "answer.batch_failed"

VALID_EVENTS = {
    EVENT_RFP_PARSED,
    EVENT_RFP_PARSE_FAILED,
    EVENT_BATCH_COMPLETED,
    EVENT_BATCH_FAILED,
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sign(secret: str, body: bytes) -> str:
    """Return the hex HMAC-SHA256 signature of `body` using `secret`."""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _load_active_endpoints(tenant_id: str, event: str) -> List[Dict[str, Any]]:
    """Return active endpoints for this tenant subscribed to `event`. Fail-open."""
    try:
        res = supabase.table(settings.WEBHOOKS_COLLECTION).select("*").eq("organization_id", tenant_id).execute()
    except Exception as exc:
        logger.warning("Webhook endpoint lookup failed: {}", str(exc)[:160])
        return []

    endpoints: List[Dict[str, Any]] = []
    for row in res.data or []:
        if not row.get("active", True):
            continue
        events = row.get("events")
        if isinstance(events, str):
            events = parse_json_safely(events, default=[])
        if not events or event in events:
            endpoints.append(row)
    return endpoints


def deliver_sync(tenant_id: str, event: str, data: Dict[str, Any]) -> None:
    """
    Synchronously deliver `event` to every subscribed endpoint for `tenant_id`.

    Used directly by the worker (sync) and as the thread target for the async
    wrapper. Fail-open and self-contained.
    """
    if not getattr(settings, "WEBHOOKS_ENABLED", True) or not tenant_id:
        return
    if event not in VALID_EVENTS:
        return

    endpoints = _load_active_endpoints(tenant_id, event)
    if not endpoints:
        return

    max_attempts = max(1, int(getattr(settings, "WEBHOOK_MAX_ATTEMPTS", 3)))
    timeout = max(1, int(getattr(settings, "WEBHOOK_TIMEOUT_SECONDS", 10)))
    sig_header = getattr(settings, "WEBHOOK_SIGNING_HEADER", "X-SmartRFP-Signature")

    for ep in endpoints:
        url = ep.get("url")
        secret = ep.get("secret") or ""
        if not url:
            continue

        envelope: Dict[str, Any] = {
            "delivery_id": str(uuid.uuid4()),
            "event": event,
            "timestamp": _utc_now(),
            "organization_id": tenant_id,
            "data": data,
        }
        body = json.dumps(envelope, default=str).encode("utf-8")
        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "User-Agent": "SmartRFP-Webhooks/1.0",
            "X-SmartRFP-Event": event,
            "X-SmartRFP-Delivery": envelope["delivery_id"],
        }
        if secret:
            headers[sig_header] = f"sha256={sign(secret, body)}"

        delivered = False
        for attempt in range(1, max_attempts + 1):
            try:
                with httpx.Client(timeout=timeout) as client:
                    resp = client.post(url, content=body, headers=headers)
                if 200 <= resp.status_code < 300:
                    delivered = True
                    break
                logger.warning(
                    "Webhook {} -> {} returned {} (attempt {}/{})",
                    event,
                    url,
                    resp.status_code,
                    attempt,
                    max_attempts,
                )
            except Exception as exc:
                logger.warning(
                    "Webhook {} -> {} failed (attempt {}/{}): {}",
                    event,
                    url,
                    attempt,
                    max_attempts,
                    str(exc)[:120],
                )
            if attempt < max_attempts:
                time.sleep(2 ** (attempt - 1))  # 1s, 2s, 4s ...

        if not delivered:
            logger.error("Webhook {} -> {} gave up after {} attempts", event, url, max_attempts)


async def deliver(tenant_id: str, event: str, data: Dict[str, Any]) -> None:
    """Async wrapper — runs delivery in a worker thread so callers don't block."""
    if not getattr(settings, "WEBHOOKS_ENABLED", True):
        return
    try:
        await asyncio.to_thread(deliver_sync, tenant_id, event, data)
    except Exception as exc:
        logger.warning("Webhook dispatch error ({}): {}", event, str(exc)[:160])
