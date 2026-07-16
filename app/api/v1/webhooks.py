"""
Webhook endpoint management.

Lets an organization register URLs to be notified when long-running jobs finish,
so clients don't have to poll. See app/services/webhook_service.py for the
delivery contract and signature scheme.

All endpoints are tenant-scoped: a caller only ever sees/manages webhooks
belonging to their own organization ("default").
"""

import json
import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.core.database import supabase
from app.services import audit_service, webhook_service
from app.utils.json_helpers import parse_json_safely

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WebhookCreate(BaseModel):
    url: str = Field(..., description="HTTPS endpoint to receive event POSTs")
    events: List[str] = Field(
        default_factory=list,
        description=f"Subscribed events (empty = all). Valid: {sorted(webhook_service.VALID_EVENTS)}",
    )
    description: Optional[str] = Field(default=None, max_length=200)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        v = (v or "").strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        if len(v) > 2000:
            raise ValueError("url too long")
        return v

    @field_validator("events")
    @classmethod
    def _validate_events(cls, v: List[str]) -> List[str]:
        invalid = [e for e in v if e not in webhook_service.VALID_EVENTS]
        if invalid:
            raise ValueError(f"Invalid events: {invalid}. Valid: {sorted(webhook_service.VALID_EVENTS)}")
        return v


def _public_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """Strip the signing secret from an endpoint before returning it."""
    events = row.get("events")
    if isinstance(events, str):
        events = parse_json_safely(events, default=[])
    return {
        "id": row.get("id"),
        "url": row.get("url"),
        "events": events or [],
        "description": row.get("description") or "",
        "active": bool(row.get("active", True)),
        "created_at": row.get("created_at"),
    }


def _load_owned(webhook_id: str, tenant_id: str) -> Dict[str, Any]:
    """Fetch a webhook by id and enforce tenant ownership (404 if not visible)."""
    res = supabase.table(settings.WEBHOOKS_COLLECTION).select("*").eq("id", str(webhook_id)).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Webhook not found")
    row = res.data[0]
    if str(row.get("organization_id")) != str(tenant_id):
        # Don't reveal existence of another tenant's resource.
        raise HTTPException(status_code=404, detail="Webhook not found")
    return row


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_webhook(
    body: WebhookCreate,
    request: Request,
):
    """
    Register a webhook endpoint. The response includes a `secret` shown ONCE â€”
    store it; incoming deliveries are signed with it (HMAC-SHA256) in the
    `X-SmartRFP-Signature` header as `sha256=<hex>`.
    """
    tenant_id = "default"
    secret = secrets.token_hex(32)
    doc = {
        "organization_id": tenant_id,
        "url": body.url,
        "secret": secret,
        "events": json.dumps(body.events),
        "description": body.description or "",
        "active": True,
        "created_by": "system",
        "created_at": _utc_now(),
    }
    try:
        res = supabase.table(settings.WEBHOOKS_COLLECTION).insert(doc).execute()
    except Exception as exc:
        logger.error("Webhook create failed: %s", str(exc)[:200])
        raise HTTPException(status_code=500, detail="Failed to register webhook")

    created = res.data[0] if res.data else doc
    # Audit logging removed for single-tenant mode
    view = _public_view(created)
    view["secret"] = secret  # returned only at creation
    return view


@router.get("")
async def list_webhooks():
    """List this organization's webhook endpoints (secrets are never returned)."""
    try:
        res = (
            supabase.table(settings.WEBHOOKS_COLLECTION).select("*").eq("organization_id", "default").execute()
        )
    except Exception as exc:
        logger.error("Webhook list failed: %s", str(exc)[:200])
        raise HTTPException(status_code=500, detail="Failed to list webhooks")
    return {"webhooks": [_public_view(r) for r in (res.data or [])]}


@router.delete("/{webhook_id}")
async def delete_webhook(
    webhook_id: str,
    request: Request,
):
    """Delete a webhook endpoint (tenant-scoped)."""
    _load_owned(webhook_id, "default")
    try:
        supabase.table(settings.WEBHOOKS_COLLECTION).delete().eq("id", str(webhook_id)).execute()
    except Exception as exc:
        logger.error("Webhook delete failed: %s", str(exc)[:200])
        raise HTTPException(status_code=500, detail="Failed to delete webhook")

    # Audit logging removed for single-tenant mode
    return {"status": "deleted", "id": webhook_id}


@router.post("/{webhook_id}/test")
async def test_webhook(
    webhook_id: str,
):
    """Send a sample `rfp.parsed` payload to verify the endpoint and signature."""
    _load_owned(webhook_id, "default")
    await webhook_service.deliver(
        "default",
        webhook_service.EVENT_RFP_PARSED,
        {"test": True, "message": "SmartRFP webhook test delivery"},
    )
    return {"status": "test_dispatched", "id": webhook_id}



