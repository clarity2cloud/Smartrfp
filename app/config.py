from typing import List, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Application
    APP_NAME: str = "SmartRFP Backend"
    ENV: str = "development"
    DEBUG: bool = True
    # Safe local default; containers set HOST=0.0.0.0 via the Dockerfile env
    HOST: str = "127.0.0.1"
    PORT: int = 8000

    # Appwrite - DATABASE AND STORAGE
    APPWRITE_ENDPOINT: str = "https://cloud.appwrite.io/v1"
    APPWRITE_PROJECT_ID: str = ""
    APPWRITE_API_KEY: str = ""
    APPWRITE_TIMEOUT: int = 30
    WORKER_QUEUE_ENABLED: bool = False
    # Change to your Redis instance.
    # Example: "redis://redis-master.sales.svc.cluster.local:6379/0"
    REDIS_URL: str = "redis://localhost:6379/0"
    WORKER_QUEUE_NAME: str = "smartrfp:jobs"
    # Master switch for all shared-Redis features (token blacklist, rate limiting,
    # response cache). When Redis is unreachable each feature degrades to an
    # in-memory fallback automatically, so this can stay True even in local dev.
    REDIS_ENABLED: bool = True

    # External OCR microservice
    OCR_SERVICE_URL: str = ""  # e.g. http://smartrfp-ocr:8001
    OCR_SERVICE_API_KEY: str = ""
    # Production DB IDs — used when ENV=production
    APPWRITE_DATABASE_ID: str = "smart_rfp"
    APPWRITE_STORAGE_BUCKET_ID: str = "documents"
    # Development/staging DB IDs — used when ENV != production
    APPWRITE_DEV_DATABASE_ID: Optional[str] = None
    APPWRITE_DEV_STORAGE_BUCKET_ID: Optional[str] = None

    @property
    def active_database_id(self) -> str:
        if self.ENV != "production" and self.APPWRITE_DEV_DATABASE_ID:
            return self.APPWRITE_DEV_DATABASE_ID
        return self.APPWRITE_DATABASE_ID

    @property
    def active_bucket_id(self) -> str:
        if self.ENV != "production" and self.APPWRITE_DEV_STORAGE_BUCKET_ID:
            return self.APPWRITE_DEV_STORAGE_BUCKET_ID
        return self.APPWRITE_STORAGE_BUCKET_ID

    # -----------------------------------------------------------------------
    # NVIDIA NIM API — cloud GPU inference
    # Text model : google/gemma-4-31b-it
    # Embed model : nvidia/llama-3.2-nv-embedqa-1b-v2
    # -----------------------------------------------------------------------
    NVIDIA_API_KEY: str = ""
    NVIDIA_MODEL: str = "meta/llama-3.3-70b-instruct"
    NVIDIA_FALLBACK_MODEL: str = "nvidia/llama-3.3-nemotron-super-49b-v1"
    NVIDIA_EMBED_MODEL: str = "nvidia/nv-embedqa-e5-v5"
    NVIDIA_VISION_MODEL: str = "meta/llama-3.2-11b-vision-instruct"
    NVIDIA_TIMEOUT: int = 60  # fail fast on hung requests; retry is cheaper than blocking
    NVIDIA_RPM: int = 30

    # Security — DEPRECATED (authentication disabled)
    # These settings are kept for backward compatibility but are not used
    SECRET_KEY: str = ""  # Optional, not used
    SSO_SECRET_KEY: Optional[str] = None  # Optional, not used
    ALGORITHM: str = "HS256"  # Optional, not used
    JWT_ALGORITHM: str = "HS256"  # Optional, not used
    JWT_ISSUER: str = ""  # Optional, not used
    THQ_AUTH_URL: str = ""  # Optional, not used
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7  # Optional, not used
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30  # Optional, not used
    JWT_ALLOWED_ALGORITHMS: str = ""  # Optional, not used
    JWT_PUBLIC_KEY: Optional[str] = None  # Optional, not used

    @property
    def jwt_allowed_algorithms(self) -> List[str]:
        """DEPRECATED: Authentication disabled."""
        return ["HS256"]

    # CORS — whitelist of allowed frontend origins
    # For production, set to your actual frontend domains via env var
    # Example: CORS_ORIGINS=https://smartrfp.thq.digital
    # IMPORTANT: Never use wildcards like http://localhost:* — always specify exact origins
    # Add your frontend URL. Example: "https://app.yourdomain.com"
    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:8080,http://localhost:8003"

    @field_validator("DEBUG", mode="before")
    @classmethod
    def parse_debug(cls, value):
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"release", "prod", "production"}:
                return False
            if normalized in {"dev", "development"}:
                return True
        return value

    def get_cors_origins(self) -> List[str]:
        if isinstance(self.CORS_ORIGINS, str):
            return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]
        return self.CORS_ORIGINS

    # Storage
    UPLOAD_MAX_SIZE: int = 104857600  # 100 MB
    ALLOWED_EXTENSIONS: str = "pdf,docx,doc,txt"

    # OCR (for page mapping in PDFs) — must be True for scanned/image-only PDFs
    ENABLE_PAGE_OCR: bool = True

    def get_allowed_extensions(self) -> List[str]:
        return [x.strip() for x in self.ALLOWED_EXTENSIONS.split(",") if x.strip()]

    # Logging
    LOG_LEVEL: str = "INFO"

    # Resend Email Service
    RESEND_API_KEY: Optional[str] = None
    RESEND_FROM_EMAIL: str = "noreply@yourdomain.com"  # Change to your email. Example: "noreply@updates.yourdomain.com"
    RESEND_FROM_NAME: str = "SmartRFP"
    SUPPORT_EMAIL: Optional[str] = None

    # OTP Settings (for local invite flows)
    OTP_EXPIRE_MINUTES: int = 10

    # Schema auto-provisioning (set True in production k8s only)
    AUTO_PROVISION_SCHEMA: bool = False

    # Billing / Credits API
    BILLING_API_TIMEOUT: int = 10
    BILLING_FALLBACK_TIMEOUT: int = 5
    BILLING_API_BASE_URL: str = (
        "http://localhost:8002"  # Change to your billing/auth service. Example: "https://auth.yourdomain.com"
    )
    BILLING_PRODUCT: str = "smartrfp"
    BILLING_SERVICE_API_KEY: Optional[str] = None

    # -----------------------------------------------------------------------
    # Credits DB (Auth project) — Appwrite
    # The credit pool lives in the auth Appwrite project/database, not the SmartRFP DB.
    # -----------------------------------------------------------------------
    AUTH_APPWRITE_ENDPOINT: Optional[str] = (
        "http://localhost:8008/v1"  # Change to your auth Appwrite instance. Example: "https://db.yourdomain.com/v1"
    )
    AUTH_APPWRITE_PROJECT_ID: Optional[str] = "69d89342002e9b9f4a61"  # Update to your auth Appwrite project ID
    AUTH_APPWRITE_API_KEY: Optional[str] = None
    AUTH_APPWRITE_DATABASE_ID: str = "69d893eb000cdd33ac03"  # Update to your auth Appwrite database ID
    AUTH_APPWRITE_CREDITS_COLLECTION_ID: Optional[str] = "credits"

    # -----------------------------------------------------------------------
    # Qdrant Vector Database — for embeddings/semantic search
    # -----------------------------------------------------------------------
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333
    QDRANT_API_KEY: Optional[str] = None
    QDRANT_USE_TLS: bool = False
    QDRANT_COLLECTION: str = "smartrfp_embeddings"
    # Full URL when Qdrant is behind a reverse proxy (overrides HOST/PORT/TLS)
    # Example for self-hosted: "https://db2.yourdomain.com"
    QDRANT_URL: Optional[str] = None

    # AI parallel generation controls
    AI_MAX_CONCURRENT: int = 4
    AI_EXTRACTION_CONCURRENT: int = 4
    AI_ANSWER_PARALLELISM: int = 5
    AI_CONTEXT_PARALLELISM: int = 8
    AI_ANSWER_CONTEXT_CHARS: int = 9000
    AI_RAG_TIMEOUT_SECONDS: int = 45
    AI_ANSWER_TIMEOUT_SECONDS: int = 180
    AI_EXTRACTION_CHUNK_CHARS: int = 18000
    AI_EXTRACTION_OVERLAP_CHARS: int = 1200
    AI_CLASSIFICATION_SAMPLE_CHARS: int = 18000
    DOCUMENT_PROCESS_WORKERS: int = 2
    # OCR concurrency — max simultaneous pdftoppm+tesseract subprocess pairs.
    # Each pair uses ~100-400 MB; keep low enough to stay under pod memory limits.
    OCR_CONCURRENCY: int = 3
    # Max image pages to OCR per PDF document.
    MAX_OCR_PAGES: int = 30

    # -----------------------------------------------------------------------
    # AI trust & grounding
    # -----------------------------------------------------------------------
    # Numeric confidence below this is flagged needs_review (0.0–1.0).
    AI_CONFIDENCE_REVIEW_THRESHOLD: float = 0.6
    # Verify that sources cited in a generated answer actually appear in the
    # retrieved context. Citations that can't be grounded are dropped and the
    # answer is flagged for review.
    AI_CITATION_VERIFICATION: bool = True
    # Per-chunk character cap when assembling RAG context, so a single long
    # chunk can't consume the whole AI_ANSWER_CONTEXT_CHARS budget.
    AI_MAX_CHARS_PER_CHUNK: int = 3500

    # -----------------------------------------------------------------------
    # Response cache (exact-match) — cuts duplicate NVIDIA NIM calls.
    # Redis-backed when available, in-memory LRU otherwise.
    # -----------------------------------------------------------------------
    LLM_CACHE_ENABLED: bool = True
    LLM_CACHE_TTL_SECONDS: int = 86400  # 24h
    EMBEDDING_CACHE_TTL_SECONDS: int = 604800  # 7d
    CACHE_MEMORY_MAX_ENTRIES: int = 2000  # in-memory fallback ceiling

    # Semantic cache — reuse a prior answer for a NEAR-IDENTICAL question (same
    # org + tone) when cosine similarity >= threshold. Deliberately high so a
    # cached answer is never served for a materially different question.
    SEMANTIC_CACHE_ENABLED: bool = True
    SEMANTIC_CACHE_THRESHOLD: float = 0.97
    SEMANTIC_CACHE_MAX_PER_ORG: int = 300
    SEMANTIC_CACHE_TTL_SECONDS: int = 86400  # 24h

    # -----------------------------------------------------------------------
    # Security audit log — fail-open (never blocks a request).
    # -----------------------------------------------------------------------
    AUDIT_LOG_ENABLED: bool = True
    AUDIT_LOG_COLLECTION: str = "audit_logs"

    # -----------------------------------------------------------------------
    # Outbound webhooks — notify customer endpoints on job completion.
    # -----------------------------------------------------------------------
    WEBHOOKS_ENABLED: bool = True
    WEBHOOKS_COLLECTION: str = "webhook_endpoints"
    WEBHOOK_TIMEOUT_SECONDS: int = 10
    WEBHOOK_MAX_ATTEMPTS: int = 3
    WEBHOOK_SIGNING_HEADER: str = "X-SmartRFP-Signature"

    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "ignore"

    def get_secret(self, key: str) -> Optional[str]:
        """Get secret value from settings."""
        return getattr(self, key, None)


settings = Settings()
