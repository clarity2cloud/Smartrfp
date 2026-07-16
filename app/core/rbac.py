"""
Role-Based Access Control (RBAC) for SmartRFP.

Implements permission matrix based on user roles and plan tiers.
Integrates with JWT roles and pricing tiers from auth.thq.digital.

Roles:
  - admin: Full tenant access, user management, billing
  - member: Can create/edit content, limited admin functions
  - viewer: Read-only access, view-only dashboards

Plan Tiers (from auth.thq.digital subscriptions):
  - free: Limited AI features, basic exports, watermarked
  - starter: Moderate AI usage, clean exports, moderate limits
  - pro: Unlimited AI usage, full exports, premium features
"""

import logging
from enum import Enum
from typing import Any, Dict, Optional

from fastapi import HTTPException

logger = logging.getLogger(__name__)


class Role(str, Enum):
    """User roles in SmartRFP."""

    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"


class PlanTier(str, Enum):
    """Subscription plan tiers."""

    FREE = "free"
    STARTER = "starter"
    STARTER_MONTHLY = "starter_monthly"
    STARTER_ANNUAL = "starter_annual"
    PRO = "pro"
    PRO_MONTHLY = "pro_monthly"
    PRO_ANNUAL = "pro_annual"
    ENTERPRISE = "enterprise"


# ---------------------------------------------------------------------------
# Permission Matrix: Role → Features
# ---------------------------------------------------------------------------

ROLE_PERMISSIONS = {
    Role.ADMIN: {
        # User Management
        "list_users": True,
        "invite_users": True,
        "change_user_role": True,
        "deactivate_users": True,
        # Organization
        "manage_organization": True,
        "view_organization_settings": True,
        # Billing
        "view_credits": True,
        "manage_billing": True,
        "view_usage_analytics": True,
        # Content
        "create_rfp": True,
        "edit_rfp": True,
        "delete_rfp": True,
        "view_all_rfps": True,
        "export_rfp": True,
        # Knowledge Base
        "manage_kb": True,
        "upload_documents": True,
        # AI Features
        "use_ai_features": True,
    },
    Role.MEMBER: {
        # User Management
        "list_users": True,
        "invite_users": False,
        "change_user_role": False,
        "deactivate_users": False,
        # Organization
        "manage_organization": False,
        "view_organization_settings": True,
        # Billing
        "view_credits": False,
        "manage_billing": False,
        "view_usage_analytics": False,
        # Content
        "create_rfp": True,
        "edit_rfp": True,
        "delete_rfp": True,
        "view_all_rfps": True,
        "export_rfp": True,
        # Knowledge Base
        "manage_kb": True,
        "upload_documents": True,
        # AI Features
        "use_ai_features": True,
    },
    Role.VIEWER: {
        # User Management
        "list_users": False,
        "invite_users": False,
        "change_user_role": False,
        "deactivate_users": False,
        # Organization
        "manage_organization": False,
        "view_organization_settings": False,
        # Billing
        "view_credits": False,
        "manage_billing": False,
        "view_usage_analytics": False,
        # Content
        "create_rfp": False,
        "edit_rfp": False,
        "delete_rfp": False,
        "view_all_rfps": True,
        "export_rfp": False,
        # Knowledge Base
        "manage_kb": False,
        "upload_documents": False,
        # AI Features
        "use_ai_features": True,
    },
}

# ---------------------------------------------------------------------------
# Feature Matrix: Plan Tier → Features
# ---------------------------------------------------------------------------

PLAN_FEATURES = {
    PlanTier.FREE: {
        "ai_features_enabled": False,
        "max_ai_calls_per_month": 0,
        "excel_export": False,
        "pdf_export": True,
        "watermark_exports": True,
        "advanced_analytics": False,
        "knowledge_base": True,
        "max_kb_documents": 5,
        "max_kb_size_mb": 50,
        "max_rfps": 3,
        "max_questions_per_rfp": 50,
        "custom_templates": False,
        "api_access": False,
        "sso": False,
    },
    PlanTier.STARTER: {
        "ai_features_enabled": True,
        "max_ai_calls_per_month": 100,
        "excel_export": False,
        "pdf_export": True,
        "watermark_exports": False,
        "advanced_analytics": True,
        "knowledge_base": True,
        "max_kb_documents": 25,
        "max_kb_size_mb": 500,
        "max_rfps": 20,
        "max_questions_per_rfp": 200,
        "custom_templates": False,
        "api_access": False,
        "sso": False,
    },
    PlanTier.STARTER_MONTHLY: {
        "ai_features_enabled": True,
        "max_ai_calls_per_month": 100,
        "excel_export": False,
        "pdf_export": True,
        "watermark_exports": False,
        "advanced_analytics": True,
        "knowledge_base": True,
        "max_kb_documents": 25,
        "max_kb_size_mb": 500,
        "max_rfps": 20,
        "max_questions_per_rfp": 200,
        "custom_templates": False,
        "api_access": False,
        "sso": False,
    },
    PlanTier.STARTER_ANNUAL: {
        "ai_features_enabled": True,
        "max_ai_calls_per_month": 150,
        "excel_export": False,
        "pdf_export": True,
        "watermark_exports": False,
        "advanced_analytics": True,
        "knowledge_base": True,
        "max_kb_documents": 25,
        "max_kb_size_mb": 500,
        "max_rfps": 20,
        "max_questions_per_rfp": 200,
        "custom_templates": True,
        "api_access": False,
        "sso": False,
    },
    PlanTier.PRO: {
        "ai_features_enabled": True,
        "max_ai_calls_per_month": -1,
        "excel_export": True,
        "pdf_export": True,
        "watermark_exports": False,
        "advanced_analytics": True,
        "knowledge_base": True,
        "max_kb_documents": -1,
        "max_kb_size_mb": -1,
        "max_rfps": -1,
        "max_questions_per_rfp": -1,
        "custom_templates": True,
        "api_access": True,
        "sso": True,
    },
    PlanTier.PRO_MONTHLY: {
        "ai_features_enabled": True,
        "max_ai_calls_per_month": 500,
        "excel_export": True,
        "pdf_export": True,
        "watermark_exports": False,
        "advanced_analytics": True,
        "knowledge_base": True,
        "max_kb_documents": -1,
        "max_kb_size_mb": -1,
        "max_rfps": -1,
        "max_questions_per_rfp": -1,
        "custom_templates": True,
        "api_access": True,
        "sso": True,
    },
    PlanTier.PRO_ANNUAL: {
        "ai_features_enabled": True,
        "max_ai_calls_per_month": 1000,
        "excel_export": True,
        "pdf_export": True,
        "watermark_exports": False,
        "advanced_analytics": True,
        "knowledge_base": True,
        "max_kb_documents": -1,
        "max_kb_size_mb": -1,
        "max_rfps": -1,
        "max_questions_per_rfp": -1,
        "custom_templates": True,
        "api_access": True,
        "sso": True,
    },
    PlanTier.ENTERPRISE: {
        "ai_features_enabled": True,
        "max_ai_calls_per_month": -1,
        "excel_export": True,
        "pdf_export": True,
        "watermark_exports": False,
        "advanced_analytics": True,
        "knowledge_base": True,
        "max_kb_documents": -1,
        "max_kb_size_mb": -1,
        "max_rfps": -1,
        "max_questions_per_rfp": -1,
        "custom_templates": True,
        "api_access": True,
        "sso": True,
    },
}


# ---------------------------------------------------------------------------
# RBAC Enforcement Functions
# ---------------------------------------------------------------------------


def check_permission(user: Dict[str, Any], permission: str) -> bool:
    """
    Check if a user has a specific permission based on their role.

    Args:
        user: JWT payload dict with 'role' field
        permission: Permission string (e.g., "create_rfp")

    Returns:
        bool: True if user has permission, False otherwise
    """
    user_role = user.get("role", Role.VIEWER)
    try:
        role = Role(user_role)
    except ValueError:
        logger.warning(f"Unknown role: {user_role}")
        return False

    perms = ROLE_PERMISSIONS.get(role, {})
    return perms.get(permission, False)


def require_permission(permission: str):
    """
    FastAPI dependency to require a specific permission.
    Raises 403 if user lacks the permission.
    """

    def _check(user: Optional[Dict[str, Any]] = None):
        if not user:
            raise HTTPException(status_code=401, detail="Unauthorized")
        if not check_permission(user, permission):
            raise HTTPException(status_code=403, detail=f"Permission denied: {permission} required")
        return user

    return _check


def get_plan_tier(user: Dict[str, Any]) -> Optional[str]:
    """Extract plan tier from JWT subscriptions."""
    for sub in user.get("subscriptions", []):
        if sub.get("product") == "smartrfp":
            plan = sub.get("plan", "free")
            return plan
    return "free"


def get_plan_features(user: Dict[str, Any]) -> Dict[str, Any]:
    """Get feature set for user's current plan."""
    plan = get_plan_tier(user)
    try:
        tier = PlanTier(plan) if plan else PlanTier.FREE
    except ValueError:
        tier = PlanTier.FREE
    return PLAN_FEATURES.get(tier, PLAN_FEATURES[PlanTier.FREE]).copy()


def check_feature(user: Dict[str, Any], feature: str) -> bool:
    """
    Check if a feature is available for the user's plan.

    Args:
        user: JWT payload dict
        feature: Feature name (e.g., "excel_export")

    Returns:
        bool: True if feature is available
    """
    features = get_plan_features(user)
    value = features.get(feature)
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0  # -1 (unlimited) or > 0 = available
    return False


def require_feature(feature: str):
    """
    FastAPI dependency to require a plan feature.
    Raises 403 if feature not available for user's plan.
    """

    def _check(user: Optional[Dict[str, Any]] = None):
        if not user:
            raise HTTPException(status_code=401, detail="Unauthorized")
        if not check_feature(user, feature):
            raise HTTPException(status_code=403, detail=f"Feature not available in your plan: {feature}")
        return user

    return _check


def require_admin(user: Dict[str, Any]) -> Dict[str, Any]:
    """Check if user is admin. Raises 403 if not."""
    if user.get("role") != Role.ADMIN:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


def get_remaining_ai_calls(user: Dict[str, Any], used_this_month: int) -> int:
    """
    Calculate remaining AI calls for the month.

    Args:
        user: JWT payload
        used_this_month: Number of calls already made this month

    Returns:
        int: Remaining calls (-1 = unlimited)
    """
    features = get_plan_features(user)
    max_calls = features.get("max_ai_calls_per_month", 0)
    if max_calls == -1:
        return -1  # Unlimited
    return max(0, max_calls - used_this_month)


def is_feature_unlimited(user: Dict[str, Any], feature: str) -> bool:
    """Check if a feature has unlimited usage for the plan."""
    features = get_plan_features(user)
    return features.get(feature) == -1
