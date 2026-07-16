"""
Qdrant Vector Database Service — SmartRFP
===========================================
Stores and retrieves embeddings from Qdrant vector database.
Replaces Appwrite embedding storage with Qdrant.
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PointStruct,
    VectorParams,
)

logger = logging.getLogger(__name__)

# Reused error string (avoids duplicated string literals — SonarQube python:S1192).
_QDRANT_UNAVAILABLE = "Qdrant unavailable"


class QdrantService:
    """
    Vector storage service using Qdrant.

    Circuit-breaker: after the first connection failure the client is marked
    unavailable and all subsequent calls return gracefully (no timeout wait).
    Reset by restarting the process or calling _reset_client().
    """

    def __init__(self):
        self._client: Optional[QdrantClient] = None
        self._unavailable: bool = False  # circuit-breaker flag
        self.collection_name: Optional[str] = None
        self.vector_dim = 1024

    # ------------------------------------------------------------------
    # Client management
    # ------------------------------------------------------------------

    def _init_client_sync(self) -> None:
        """Blocking init — always called via asyncio.to_thread."""
        from app.config import settings

        api_key = settings.QDRANT_API_KEY
        self.collection_name = settings.QDRANT_COLLECTION or "smartrfp"

        if settings.QDRANT_URL:
            # Reverse-proxy URL (e.g. https://db2.thq.digital)
            logger.info("Connecting to Qdrant via URL %s", settings.QDRANT_URL)
            self._client = QdrantClient(
                url=settings.QDRANT_URL,
                api_key=api_key,
                timeout=5,
            )
        else:
            host = settings.QDRANT_HOST
            port = settings.QDRANT_PORT
            use_tls = settings.QDRANT_USE_TLS
            logger.info("Connecting to Qdrant at %s:%s (TLS=%s)", host, port, use_tls)
            self._client = QdrantClient(
                host=host,
                port=port,
                api_key=api_key,
                https=use_tls,
                timeout=5,
            )

        self._ensure_collection()

    async def _get_client_async(self) -> Optional[QdrantClient]:
        """Return Qdrant client, initialising lazily in a thread."""
        if self._unavailable:
            return None
        if self._client is not None:
            return self._client
        try:
            await asyncio.to_thread(self._init_client_sync)
        except Exception as exc:
            logger.warning("Qdrant unreachable — vector search disabled: %s", exc)
            self._client = None
            self._unavailable = True
            return None
        return self._client

    def _reset_client(self) -> None:
        self._client = None
        self._unavailable = False

    def _ensure_collection(self):
        client = self._client
        collection_name = self.collection_name

        try:
            collection_info = client.get_collection(collection_name)
            params = collection_info.config.params
            vectors_config = getattr(params, "vectors", None)

            if isinstance(vectors_config, dict) and len(vectors_config) == 0:
                logger.warning("Collection '%s' has empty vector config, recreating...", collection_name)
                client.delete_collection(collection_name)
                raise ValueError("empty vector config")
            elif vectors_config is None:
                logger.warning("Collection '%s' has no vector config, recreating...", collection_name)
                client.delete_collection(collection_name)
                raise ValueError("no vector config")
            elif hasattr(vectors_config, "size") and vectors_config.size == self.vector_dim:
                logger.info("Qdrant collection '%s' OK (size=%d)", collection_name, vectors_config.size)
                return
            elif hasattr(vectors_config, "size") and vectors_config.size != self.vector_dim:
                logger.warning(
                    "Collection '%s' has wrong dimension %d (expected %d), recreating...",
                    collection_name,
                    vectors_config.size,
                    self.vector_dim,
                )
                client.delete_collection(collection_name)
                raise ValueError("dimension mismatch")
            else:
                logger.info("Qdrant collection '%s' already exists", collection_name)
                return

        except ValueError:
            pass  # fall through to create
        except Exception as exc:
            # Connection error (timeout, refused) — don't attempt create, just propagate
            err = str(exc).lower()
            if any(k in err for k in ("timed out", "timeout", "connection", "refused", "unreachable")):
                raise
            logger.warning("Collection check failed: %s", exc)

        logger.info("Creating Qdrant collection '%s' (size=%d, COSINE)", collection_name, self.vector_dim)
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=self.vector_dim, distance=Distance.COSINE),
        )
        logger.info("Created Qdrant collection '%s'", collection_name)

    # ------------------------------------------------------------------
    # Store
    # ------------------------------------------------------------------

    async def store_chunk(self, chunk_id: str, embedding: List[float], chunk_data: Dict[str, Any]) -> bool:
        client = await self._get_client_async()
        if client is None:
            return False

        if not embedding or not isinstance(embedding, (list, tuple)) or len(embedding) == 0:
            logger.warning("Cannot store chunk %s: missing or invalid embedding", chunk_id)
            return False

        point = PointStruct(
            id=self._id_to_int(chunk_id),
            vector=embedding,
            payload={
                "chunk_id": chunk_id,
                "document_id": chunk_data.get("document_id"),
                "tenant_id": chunk_data.get("tenant_id"),
                "content": chunk_data.get("content"),
                "metadata": chunk_data.get("metadata", {}),
                "char_count": chunk_data.get("char_count", 0),
                "start_position": chunk_data.get("start_position", 0),
                "chunk_index": chunk_data.get("chunk_index", 0),
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        try:
            await asyncio.to_thread(client.upsert, collection_name=self.collection_name, points=[point])
            return True
        except Exception as exc:
            logger.error("Error storing chunk in Qdrant: %s", exc)
            return False

    async def store_chunks_batch(self, chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
        client = await self._get_client_async()
        if client is None:
            return {"success": False, "error": _QDRANT_UNAVAILABLE, "stored_count": 0, "failed_count": len(chunks)}

        points = []
        skipped_count = 0
        for chunk in chunks:
            chunk_id = chunk.get("chunk_id")
            embedding = chunk.get("embedding")
            chunk_data = chunk.get("data", {})

            if not chunk_id:
                skipped_count += 1
                continue

            if not embedding or not isinstance(embedding, (list, tuple)) or len(embedding) == 0:
                logger.warning("Skipping chunk %s: invalid embedding", chunk_id)
                skipped_count += 1
                continue

            points.append(
                PointStruct(
                    id=self._id_to_int(chunk_id),
                    vector=embedding,
                    payload={
                        "chunk_id": chunk_id,
                        "document_id": chunk_data.get("document_id"),
                        "tenant_id": chunk_data.get("tenant_id"),
                        "content": chunk_data.get("content"),
                        "metadata": chunk_data.get("metadata", {}),
                        "char_count": chunk_data.get("char_count", 0),
                        "start_position": chunk_data.get("start_position", 0),
                        "chunk_index": chunk_data.get("chunk_index", 0),
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
            )

        if skipped_count:
            logger.info("Skipped %d/%d chunks with invalid embeddings", skipped_count, len(chunks))

        if not points:
            return {"success": True, "stored_count": 0, "failed_count": len(chunks)}

        logger.info(
            "Upserting %d points to '%s' | vector_dim=%d",
            len(points),
            self.collection_name,
            len(points[0].vector) if points[0].vector else 0,
        )
        try:
            result = await asyncio.to_thread(client.upsert, collection_name=self.collection_name, points=points)
            logger.info("Upsert succeeded: %s", result)
            return {"success": True, "stored_count": len(points), "failed_count": len(chunks) - len(points)}
        except Exception as exc:
            logger.error("Qdrant upsert failed: %s", exc)
            return {"success": False, "error": str(exc), "stored_count": 0, "failed_count": len(chunks)}

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    async def search_similar(
        self,
        query_embedding: List[float],
        tenant_id: str,
        top_k: int = 5,
        min_score: float = 0.7,
    ) -> List[Dict[str, Any]]:
        client = await self._get_client_async()
        if client is None:
            return []

        try:
            response = await asyncio.to_thread(
                client.query_points,
                collection_name=self.collection_name,
                query=query_embedding,
                query_filter=Filter(must=[FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id))]),
                limit=top_k,
                score_threshold=min_score,
            )
            results = getattr(response, "points", response)

            return [
                {
                    "chunk_id": (p.payload or {}).get("chunk_id"),
                    "document_id": (p.payload or {}).get("document_id"),
                    "content": (p.payload or {}).get("content"),
                    "chunk_text": (p.payload or {}).get("content"),
                    "metadata": (p.payload or {}).get("metadata", {}),
                    "similarity": p.score,
                    "similarity_score": p.score,
                    "char_count": (p.payload or {}).get("char_count", 0),
                    "chunk_index": (p.payload or {}).get("chunk_index", 0),
                    "source": (p.payload or {}).get("metadata", {}).get("title", "Knowledge Base"),
                }
                for p in results
            ]
        except Exception as exc:
            logger.error("Error searching Qdrant: %s", exc)
            return []

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    async def delete_document_chunks(self, document_id: str, tenant_id: str) -> Dict[str, Any]:
        client = await self._get_client_async()
        if client is None:
            return {"success": False, "error": _QDRANT_UNAVAILABLE}

        try:
            await asyncio.to_thread(
                client.delete,
                collection_name=self.collection_name,
                points_selector=FilterSelector(
                    filter=Filter(
                        must=[
                            FieldCondition(key="document_id", match=MatchValue(value=document_id)),
                            FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
                        ]
                    )
                ),
            )
            logger.info("Deleted chunks for document %s", document_id)
            return {"success": True, "document_id": document_id}
        except Exception as exc:
            logger.error("Error deleting document chunks: %s", exc)
            return {"success": False, "error": str(exc)}

    async def delete_tenant_embeddings(self, tenant_id: str) -> Dict[str, Any]:
        client = await self._get_client_async()
        if client is None:
            return {"success": False, "error": _QDRANT_UNAVAILABLE}

        try:
            await asyncio.to_thread(
                client.delete,
                collection_name=self.collection_name,
                points_selector=FilterSelector(
                    filter=Filter(must=[FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id))])
                ),
            )
            logger.info("Deleted all embeddings for tenant %s", tenant_id)
            return {"success": True, "tenant_id": tenant_id}
        except Exception as exc:
            logger.error("Error deleting tenant embeddings: %s", exc)
            return {"success": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    def _id_to_int(self, chunk_id: str) -> int:
        return abs(hash(chunk_id)) % (2**31)


qdrant_service = QdrantService()
