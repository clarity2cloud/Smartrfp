"""
RBAC helpers for SmartRFP.

NOTE: Authentication has been disabled. This module provides helper functions
for role-based access control that operate on user dicts returned by auth services.
All authentication-related functions are now stubs that return empty dicts or
default values.
"""

from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Request, status

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

THIS_PRODUCT: str = "smartrfp"

# ---------------------------------------------------------------------------
# FastAPI dependency stub (no-op, authentication disabled)
# ---------------------------------------------------------------------------


async def require_auth(
    request: Request = None,
    credentials: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    DEPRECATED: Stub FastAPI dependency (authentication disabled).

    This function is kept for backward compatibility but does not perform
    authentication. Routes that depend on this will always receive an empty dict.

    Usage (for backward compatibility):
        @router.get("/endpoint")
        async def endpoint(user: Dict[str, Any] = Depends(require_auth)):
            # user is now an empty dict
    """
    return {}


# ---------------------------------------------------------------------------
# RBAC helpers (operate on the user dict — no DB round-trips)
# ---------------------------------------------------------------------------


def has_permission(user: Dict[str, Any], permission: str) -> bool:
    """
    Return True if the user has the given permission string.
    Admins bypass all permission checks (per PDF Section 6).
    """
    if user.get("role") == "admin":
        return True
    return permission in user.get("permissions", [])


def require_permission(permission: str):
    """
    DEPRECATED: Dependency factory (no-op).

    Authentication has been disabled. This function is kept for backward
    compatibility but does not enforce permission checks.
    """

    async def _dep(user: Dict[str, Any] = None) -> Dict[str, Any]:
        return user or {}

    return _dep


def require_role(roles: List[str]):
    """
    DEPRECATED: Dependency factory (no-op).

    Authentication has been disabled. This function is kept for backward
    compatibility but does not enforce role checks.
    """

    async def _dep(user: Dict[str, Any] = None) -> Dict[str, Any]:
        return user or {}

    return _dep


def get_smartrfp_plan(user: Dict[str, Any]) -> str:
    """Return the user's SmartRFP plan (free | starter | pro)."""
    sub = next(
        (s for s in user.get("subscriptions", []) if s.get("product") == THIS_PRODUCT),
        None,
    )
    if not sub:
        return "free"
    if sub.get("status") != "active":
        return "free"
    return sub.get("plan", "free")


# ---------------------------------------------------------------------------
# Backward-compatible AuthMiddleware class (stub)
# (keeps existing `auth_middleware.get_current_user(token)` call sites working)
# ---------------------------------------------------------------------------


class AuthMiddleware:
    """
    DEPRECATED: Backward-compatible stub.

    Authentication has been disabled. Methods return empty/default values.
    """

    async def get_current_user(
        self,
        credentials: Any = None,
        request: Any = None,
    ) -> Dict[str, Any]:
        """Returns empty dict (authentication disabled)."""
        return {}

    async def get_current_user_optional(
        self,
        credentials: Any = None,
        request: Any = None,
    ) -> Dict[str, Any]:
        """Returns empty dict (authentication disabled)."""
        return {}

    def get_user_organizations(self, user_id: str) -> list:
        """Returns empty list (authentication disabled)."""
        return []

    def verify_organization_access(self, user: Dict[str, Any], organization_id: str) -> bool:
        """Returns True (authentication disabled)."""
        return True

    def require_organization_access(self, user: Dict[str, Any], organization_id: str):
        """No-op (authentication disabled)."""
        pass

    def get_user_role(self, user_id: str, organization_id: str) -> str:
        """Returns 'admin' (authentication disabled)."""
        return "admin"

    def require_admin(self, user: Dict[str, Any], organization_id: Any = None):
        """No-op (authentication disabled)."""
        pass

    def require_contributor_or_above(self, user: Dict[str, Any], organization_id: Any = None):
        """No-op (authentication disabled)."""
        pass


auth_middleware = AuthMiddleware()
