"""
Database client for SmartRFP.

All data & storage → Appwrite (AppwriteDB wrapper).
Authentication is handled externally by auth.thq.digital via JWT.
"""

from app.config import settings
from app.core.appwrite_client import (
    AppwriteDB,
    create_appwrite_db,
    create_appwrite_db_for,
)

# ---------------------------------------------------------------------------
# Appwrite client — DATABASE AND STORAGE
# ---------------------------------------------------------------------------

db: AppwriteDB = create_appwrite_db()

# Backward-compatibility alias so existing `from app.core.database import supabase`
# imports continue to work without changes in every data-layer file.
supabase: AppwriteDB = db


# ---------------------------------------------------------------------------
# Auth/Billing DB (credits live in thq-digital-auth-prod)
# ---------------------------------------------------------------------------
def _create_auth_db() -> AppwriteDB:
    endpoint = settings.AUTH_APPWRITE_ENDPOINT or settings.APPWRITE_ENDPOINT
    project_id = settings.AUTH_APPWRITE_PROJECT_ID or settings.APPWRITE_PROJECT_ID
    api_key = settings.AUTH_APPWRITE_API_KEY or settings.APPWRITE_API_KEY

    # If auth credentials aren't configured, fall back to the primary DB to keep
    # local/dev environments working with the legacy collections.
    if not project_id or not api_key:
        return db

    return create_appwrite_db_for(
        endpoint=endpoint,
        project_id=project_id,
        api_key=api_key,
        database_id=settings.AUTH_APPWRITE_DATABASE_ID,
        bucket_id=settings.active_bucket_id,
    )


auth_db: AppwriteDB = _create_auth_db()
