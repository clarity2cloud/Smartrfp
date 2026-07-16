import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import settings

logger = logging.getLogger(__name__)


def queue_enabled() -> bool:
    return bool(getattr(settings, "WORKER_QUEUE_ENABLED", False))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RedisJobQueue:
    def __init__(self) -> None:
        self.redis_url = getattr(settings, "REDIS_URL", "redis://localhost:6379/0")
        self.queue_name = getattr(settings, "WORKER_QUEUE_NAME", "smartrfp:jobs")
        self._client = None

    def _get_client(self):
        if self._client is None:
            from redis import Redis

            self._client = Redis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=30,
                socket_timeout=30,
                health_check_interval=30,
                retry_on_timeout=True,
            )
        return self._client

    def _reset_client(self) -> None:
        """Discard the cached client so the next call reconnects from scratch."""
        try:
            if self._client is not None:
                self._client.close()
        except Exception:
            pass
        self._client = None

    async def enqueue(self, job_type: str, payload: Dict[str, Any]) -> str:
        job_id = payload.get("job_id") or str(uuid.uuid4())
        message = {
            "job_id": job_id,
            "type": job_type,
            "payload": payload,
            "attempts": 0,
            "created_at": utc_now(),
        }
        try:
            await asyncio.to_thread(lambda: self._get_client().lpush(self.queue_name, json.dumps(message)))
        except Exception:
            self._reset_client()
            raise
        logger.info("Queued job id=%s type=%s", job_id, job_type)
        return job_id

    async def pop(self, timeout: int = 5) -> Optional[Dict[str, Any]]:
        try:
            item = await asyncio.to_thread(lambda: self._get_client().brpop(self.queue_name, timeout=timeout))
        except Exception:
            self._reset_client()
            raise
        if not item:
            return None
        _, raw = item
        return json.loads(raw)

    async def requeue(self, message: Dict[str, Any], delay_seconds: float = 0) -> None:
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        try:
            await asyncio.to_thread(lambda: self._get_client().lpush(self.queue_name, json.dumps(message)))
        except Exception:
            self._reset_client()
            raise


job_queue = RedisJobQueue()
