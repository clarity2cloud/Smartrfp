"""
Embedding Service — SmartRFP
=============================
Uses NVIDIA NIM embedding API.
Model: nvidia/nv-embedqa-e5-v5  →  1024-dimensional embeddings.
"""

import logging
import time
from typing import Any, Dict, List, Optional

import numpy as np

from app.config import settings
from app.core import cache
from app.services.document_service import document_service

logger = logging.getLogger(__name__)


class EmbeddingService:
    """
    Text embedding service using NVIDIA NIM API.
    Produces 1024-dimensional vectors via nvidia/nv-embedqa-e5-v5.
    """

    @property
    def EMBEDDING_MODEL(self):
        from app.config import settings

        return settings.NVIDIA_EMBED_MODEL

    EMBEDDING_DIM = 1024
    MAX_CHARS = 8000

    def __init__(self):
        self.embedding_dimension = self.EMBEDDING_DIM
        self.max_chars_per_chunk = self.MAX_CHARS
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import AsyncOpenAI

            from app.config import settings

            self._client = AsyncOpenAI(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key=settings.NVIDIA_API_KEY,
            )
        return self._client

    # ------------------------------------------------------------------
    # Core embedding
    # ------------------------------------------------------------------

    async def generate_embedding(self, text: str, task_type: str = "retrieval_document") -> Optional[List[float]]:
        """Generate a 2048-dim embedding for a single text."""
        try:
            cleaned = text.strip()[: self.MAX_CHARS]
            if not cleaned:
                return None

            # Exact-match cache: identical text + model + task reuses the vector
            # instead of re-calling the NIM embedding API (helps the repeated
            # query path — the same question re-asked across bids).
            input_type = "passage" if "document" in task_type else "query"
            cache_key = cache.make_key("embed", self.EMBEDDING_MODEL, input_type, cleaned)
            cached = cache.get(cache_key)
            if isinstance(cached, list) and cached:
                return cached

            client = self._get_client()
            resp = await client.embeddings.create(
                model=self.EMBEDDING_MODEL,
                input=cleaned,
                encoding_format="float",
                extra_body={"input_type": input_type, "truncate": "END"},
            )
            embedding = resp.data[0].embedding
            if embedding:
                cache.set(cache_key, embedding, getattr(settings, "EMBEDDING_CACHE_TTL_SECONDS", 604800))
            return embedding
        except Exception as e:
            logger.error(f"generate_embedding error: {e}")
            return None

    async def generate_embeddings_batch(self, texts: List[str], batch_size: int = 32) -> List[Optional[List[float]]]:
        """Generate embeddings for multiple texts in batches."""
        results: List[Optional[List[float]]] = []
        cleaned = [t.strip()[: self.MAX_CHARS] for t in texts]

        for i in range(0, len(cleaned), batch_size):
            batch = cleaned[i : i + batch_size]
            valid_indices = [j for j, t in enumerate(batch) if t]
            valid_texts = [batch[j] for j in valid_indices]

            batch_results: List[Optional[List[float]]] = [None] * len(batch)
            if valid_texts:
                try:
                    client = self._get_client()
                    resp = await client.embeddings.create(
                        model=self.EMBEDDING_MODEL,
                        input=valid_texts,
                        encoding_format="float",
                        extra_body={"input_type": "passage", "truncate": "END"},
                    )
                    for k, data in enumerate(resp.data):
                        batch_results[valid_indices[k]] = data.embedding
                except Exception as e:
                    logger.error(f"generate_embeddings_batch error (batch {i}): {e}")

            results.extend(batch_results)

        return results

    # ------------------------------------------------------------------
    # Document chunking + embedding
    # ------------------------------------------------------------------

    async def embed_document(
        self, text: str, chunk_size: int = 1000, overlap: int = 200, rfp_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Chunk a document and embed each chunk."""
        embed_start = time.time()
        try:
            if rfp_id:
                logger.info(f"[{rfp_id}] Starting document chunking | text_length={len(text)}")

            chunks = document_service.chunk_text(
                text=text, chunk_size=chunk_size, overlap=overlap, preserve_sentences=True
            )
            if not chunks:
                logger.warning("No chunks created from document text")
                return []

            if rfp_id:
                logger.info(f"[{rfp_id}] Created {len(chunks)} chunks | chunk_size={chunk_size} | overlap={overlap}")

            chunk_texts = [c["text"] for c in chunks]

            if rfp_id:
                logger.info(f"[{rfp_id}] Starting embedding generation | chunks={len(chunks)}")

            embeddings = await self.generate_embeddings_batch(chunk_texts)

            # Count valid embeddings
            valid_count = sum(1 for e in embeddings if e and (isinstance(e, list) and len(e) > 0))

            if rfp_id:
                embed_duration = time.time() - embed_start
                logger.info(
                    f"[{rfp_id}] Embedding generation completed | "
                    f"valid={valid_count}/{len(embeddings)} | duration={embed_duration:.2f}s"
                )

            result = [
                {**chunk, "embedding": embeddings[i], "embedding_model": self.EMBEDDING_MODEL}
                for i, chunk in enumerate(chunks)
            ]

            return result
        except Exception as e:
            if rfp_id:
                logger.exception(f"[{rfp_id}] Embedding generation failed: {e}")
            else:
                logger.error(f"embed_document error: {e}")
            return []

    async def embed_knowledge_base_document(
        self,
        document_text: str,
        document_id: str,
        document_metadata: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Embed a KB document and attach document-level metadata to each chunk."""
        try:
            chunks = await self.embed_document(document_text)
            for chunk in chunks:
                chunk["document_id"] = document_id
                if document_metadata:
                    chunk["document_metadata"] = document_metadata
            return chunks
        except Exception as e:
            logger.error(f"embed_knowledge_base_document error: {e}")
            return []

    # ------------------------------------------------------------------
    # Similarity helpers
    # ------------------------------------------------------------------

    def calculate_similarity(self, embedding1: List[float], embedding2: List[float]) -> float:
        """Cosine similarity between two embedding vectors."""
        try:
            v1 = np.array(embedding1)
            v2 = np.array(embedding2)
            n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
            if n1 == 0 or n2 == 0:
                return 0.0
            return float(np.clip(np.dot(v1, v2) / (n1 * n2), 0.0, 1.0))
        except Exception as e:
            logger.error(f"calculate_similarity error: {e}")
            return 0.0

    def find_most_similar(
        self,
        query_embedding: List[float],
        candidate_embeddings: List[Dict[str, Any]],
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        """Return top-k most similar candidates ranked by cosine similarity."""
        try:
            scored = [
                {**c, "similarity_score": self.calculate_similarity(query_embedding, c["embedding"])}
                for c in candidate_embeddings
                if c.get("embedding")
            ]
            scored.sort(key=lambda x: x["similarity_score"], reverse=True)
            return scored[:top_k]
        except Exception as e:
            logger.error(f"find_most_similar error: {e}")
            return []

    async def rerank_results(self, query: str, results: List[Dict[str, Any]], top_k: int = 5) -> List[Dict[str, Any]]:
        """Re-rank search results using query embedding similarity."""
        try:
            q_emb = await self.generate_embedding(query, task_type="query")
            if not q_emb:
                return results[:top_k]
            for r in results:
                if r.get("embedding"):
                    r["rerank_score"] = self.calculate_similarity(q_emb, r["embedding"])
            results.sort(key=lambda x: x.get("rerank_score", 0), reverse=True)
            return results[:top_k]
        except Exception as e:
            logger.error(f"rerank_results error: {e}")
            return results[:top_k]

    async def get_embedding_stats(self, embeddings: List[Dict[str, Any]]) -> Dict[str, Any]:
        total = len(embeddings)
        with_emb = sum(1 for e in embeddings if e.get("embedding"))
        avg_size = sum(e.get("char_count", 0) for e in embeddings) / total if total else 0
        return {
            "total_chunks": total,
            "chunks_with_embeddings": with_emb,
            "chunks_without_embeddings": total - with_emb,
            "average_chunk_size": avg_size,
            "embedding_model": self.EMBEDDING_MODEL,
            "embedding_dimension": self.EMBEDDING_DIM,
        }


embedding_service = EmbeddingService()
