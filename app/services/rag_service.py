import asyncio
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from app.config import settings
from app.core.database import supabase
from app.services.embedding_service import embedding_service
from app.services.qdrant_service import qdrant_service

logger = logging.getLogger(__name__)

# Max characters from any single retrieved chunk when assembling RAG context.
_MAX_CHARS_PER_CHUNK = max(500, int(getattr(settings, "AI_MAX_CHARS_PER_CHUNK", 3500)))


class RAGService:
    """Retrieval-Augmented Generation service for knowledge base search."""

    def __init__(self):
        self.embedding_service = embedding_service
        self.qdrant_service = qdrant_service
        self.min_similarity_threshold = 0.3
        self.default_top_k = 5

    async def _insert_kb_chunk(self, chunk_data: Dict[str, Any]) -> bool:
        """Insert a KB chunk with retries for transient Appwrite/network failures."""
        chunk_id = chunk_data.get("id")

        def _do_insert(data: Dict[str, Any] = chunk_data) -> Any:
            return supabase.table("knowledge_base_chunks").insert(data).execute()

        for attempt in range(1, 4):
            try:
                await asyncio.to_thread(_do_insert)
                return True
            except Exception as exc:
                logger.warning(
                    "KB chunk insert failed chunk_id=%s attempt=%d/3 error_type=%s error=%r",
                    chunk_id,
                    attempt,
                    type(exc).__name__,
                    exc,
                )
                if attempt < 3:
                    await asyncio.sleep(2.0 * attempt)

        return False

    async def search_knowledge_base(
        self,
        query: str,
        tenant_id: str,
        top_k: Optional[int] = None,
        min_similarity: Optional[float] = None,
        filters: Optional[Dict[str, Any]] = None,
        rfp_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Search knowledge base using semantic similarity via Qdrant.

        Args:
            query: Search query text
            tenant_id: Tenant ID to filter results (replaces organization_id)
            top_k: Number of top results to return
            min_similarity: Minimum similarity threshold
            filters: Optional additional filters
            rfp_id: Optional RFP ID to prioritize/restrict context

        Returns:
            Search results with context and metadata
        """
        top_k = top_k or self.default_top_k
        min_similarity = min_similarity or self.min_similarity_threshold

        try:
            # Generate query embedding
            query_embedding = await self.embedding_service.generate_embedding(query, task_type="retrieval_query")

            if not query_embedding:
                return {"success": False, "error": "Failed to generate query embedding", "results": [], "context": ""}

            # Vector search via Qdrant
            try:
                # Search Qdrant with tenant_id filter
                search_results = await self.qdrant_service.search_similar(
                    query_embedding=query_embedding,
                    tenant_id=tenant_id,
                    top_k=top_k * 3,  # Fetch more for filtering
                    min_score=min_similarity,
                )

                # Filter results based on RFP context
                results = []
                for res in search_results:
                    metadata = res.get("metadata", {})
                    doc_rfp_id = metadata.get("rfp_id")

                    # Logic:
                    # 1. If doc has NO rfp_id -> It's a general KB doc -> Include it.
                    # 2. If doc has rfp_id == current rfp_id -> It's THIS RFP -> Include it.
                    # 3. If doc has rfp_id != current rfp_id -> It's a DIFFERENT RFP -> Exclude it.

                    if rfp_id:
                        if doc_rfp_id and str(doc_rfp_id) != str(rfp_id):
                            continue  # Skip other RFPs

                    results.append(res)
                    if len(results) >= top_k:
                        break

            except Exception as db_error:
                # Fallback: If vector search not available, do text search
                logger.warning(f"Vector search failed, using fallback: {db_error}")
                results = await self._fallback_search(query, tenant_id, top_k)

            # Format results
            formatted_results = []
            context_parts = []

            for i, result in enumerate(results):
                metadata = result.get("metadata", {}) or {}
                source_title = result.get("source") or metadata.get("title") or result.get("title") or "Knowledge Base"
                source_filename = metadata.get("filename") or metadata.get("file_name") or ""
                formatted_result = {
                    "rank": i + 1,
                    "document_id": result.get("document_id"),
                    "chunk_text": result.get("chunk_text") or result.get("content"),
                    "similarity_score": result.get("similarity", 0),
                    "metadata": metadata,
                    "source": source_title,
                    "filename": source_filename,
                }
                formatted_results.append(formatted_result)

                # Build context for AI with structured source marker
                # Format: [Source: Title | filename] — parsed by ai_service._sources_from_context()
                source_marker = f"[Source: {source_title}"
                if source_filename:
                    source_marker += f" | {source_filename}"
                source_marker += "]"
                # Per-chunk character cap so one long chunk can't consume the whole
                # downstream context budget (AI_ANSWER_CONTEXT_CHARS), starving the
                # other retrieved sources.
                chunk_text = formatted_result["chunk_text"] or ""
                if len(chunk_text) > _MAX_CHARS_PER_CHUNK:
                    chunk_text = chunk_text[:_MAX_CHARS_PER_CHUNK].rstrip() + " […]"
                context_parts.append(f"{source_marker}\n{chunk_text}")

            # Combine context
            combined_context = "\n\n---\n\n".join(context_parts)

            return {
                "success": True,
                "query": query,
                "results": formatted_results,
                "total_results": len(formatted_results),
                "context": combined_context,
                "confidence": self._calculate_confidence(formatted_results),
            }

        except Exception as e:
            return {"success": False, "error": f"Knowledge base search failed: {str(e)}", "results": [], "context": ""}

    async def _fallback_search(self, query: str, tenant_id: str, top_k: int) -> List[Dict[str, Any]]:
        """
        Fallback keyword-based search when Qdrant is unavailable.
        Fetches all chunks for the tenant and scores by keyword overlap.
        """
        try:
            # Fetch all chunks for this tenant from Appwrite (without embeddings)
            response = (
                supabase.table("knowledge_base_chunks")
                .select("id, document_id, content, metadata, char_count, chunk_index")
                .eq("organization_id", tenant_id)
                .limit(500)
                .execute()
            )

            chunks = response.data if response.data else []
            if not chunks:
                return []

            # Simple keyword scoring — count overlapping words
            query_words = set(w.lower() for w in query.split() if len(w) > 2)

            scored = []
            for chunk in chunks:
                content = (chunk.get("content") or "").lower()
                matches = sum(1 for w in query_words if w in content)
                if matches > 0:
                    chunk["similarity_score"] = matches / len(query_words) if query_words else 0
                    scored.append(chunk)

            scored.sort(key=lambda x: x.get("similarity_score", 0), reverse=True)
            return scored[:top_k]

        except Exception as e:
            logger.error(f"Fallback search error: {e}")
            return []

    async def get_context_for_question(
        self,
        question: str,
        tenant_id: Optional[str] = None,
        rfp_id: Optional[str] = None,
        organization_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Retrieve relevant context for answering a specific question.

        Args:
            question: The question to answer
            tenant_id: Tenant ID (replaces organization_id)
            organization_id: Legacy alias for tenant_id (kept for backward-compatibility)
            rfp_id: Optional RFP ID to scope the context

        Returns:
            Context and relevant chunks
        """
        try:
            effective_tenant_id = tenant_id or organization_id
            if not effective_tenant_id:
                return {
                    "has_context": False,
                    "context": "",
                    "sources": [],
                    "confidence": "low",
                    "error": "Missing tenant_id/organization_id",
                }
            filters: Dict[str, Any] = {}

            # Search knowledge base
            search_result = await self.search_knowledge_base(
                query=question, tenant_id=effective_tenant_id, top_k=5, filters=filters, rfp_id=rfp_id
            )

            if not search_result["success"]:
                return {"has_context": False, "context": "", "sources": [], "confidence": "low"}

            # Extract sources with title + filename for frontend display
            sources = [
                {
                    "document_id": r["document_id"],
                    "source": r["source"],
                    "filename": r.get("filename", ""),
                    "similarity": r["similarity_score"],
                }
                for r in search_result["results"]
            ]

            return {
                "has_context": len(search_result["results"]) > 0,
                "context": search_result["context"],
                "sources": sources,
                "confidence": search_result["confidence"],
                "total_sources": len(sources),
            }

        except Exception as e:
            return {"has_context": False, "context": "", "sources": [], "confidence": "low", "error": str(e)}

    async def index_document(
        self,
        document_text: str,
        document_id: str,
        tenant_id: str,
        metadata: Optional[Dict[str, Any]] = None,
        rfp_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Index a document into the knowledge base.
        Stores embeddings in Qdrant, metadata in Appwrite.

        Args:
            document_text: Full document text
            document_id: Unique document ID
            tenant_id: Tenant ID (replaces organization_id)
            metadata: Optional document metadata
            rfp_id: Optional RFP ID for logging

        Returns:
            Indexing result
        """
        try:
            if rfp_id:
                logger.info(
                    f"[{rfp_id}] Starting KB indexing | doc_id={document_id} | text_length={len(document_text)}"
                )

            # Embed the document
            embedding_start = time.time()
            embedded_chunks = await self.embedding_service.embed_knowledge_base_document(
                document_text=document_text, document_id=document_id, document_metadata=metadata
            )

            if rfp_id:
                embed_duration = time.time() - embedding_start
                logger.info(
                    f"[{rfp_id}] Embeddings ready | chunks={len(embedded_chunks)} | duration={embed_duration:.2f}s"
                )

            if not embedded_chunks:
                return {"success": False, "error": "Failed to generate embeddings", "chunks_indexed": 0}

            # Store chunks: Qdrant for vectors, Appwrite for metadata
            indexed_count = 0
            qdrant_chunks = []

            for chunk in embedded_chunks:
                try:
                    chunk_id = str(uuid.uuid4())
                    embedding = chunk.get("embedding")

                    # Validate embedding before proceeding
                    if not embedding or (isinstance(embedding, list) and len(embedding) == 0):
                        logger.warning(f"Skipping chunk due to invalid embedding: {chunk_id}")
                        continue

                    # Prepare Appwrite chunk data (without embedding)
                    chunk_data = {
                        "id": chunk_id,
                        "document_id": document_id,
                        "organization_id": tenant_id,  # Using tenant_id as organization_id for compatibility
                        "chunk_index": chunk["chunk_index"],
                        "content": chunk["text"],
                        "metadata": json.dumps(metadata) if metadata else None,
                        "char_count": chunk["char_count"],
                        "start_position": chunk.get("start_pos", 0),
                    }

                    # Store in Appwrite (without embedding). Keep this resilient:
                    # large RFPs can create hundreds of chunks, so transient
                    # db.thq.digital connection resets should not stop indexing.
                    if not await self._insert_kb_chunk(chunk_data):
                        logger.warning("Skipping KB chunk after retries chunk_id=%s", chunk_id)
                        continue

                    # Log embedding info for debugging
                    emb_info = (
                        f"dim={len(embedding) if isinstance(embedding, list) else 'invalid'}" if embedding else "None"
                    )
                    logger.debug(f"Indexing chunk {chunk_id}: embedding {emb_info}")

                    # Prepare Qdrant chunk data
                    qdrant_chunks.append(
                        {
                            "chunk_id": chunk_id,
                            "embedding": embedding,
                            "data": {
                                "document_id": document_id,
                                "tenant_id": tenant_id,
                                "content": chunk["text"],
                                "metadata": metadata or {},
                                "char_count": chunk["char_count"],
                                "start_position": chunk.get("start_pos", 0),
                                "chunk_index": chunk["chunk_index"],
                            },
                        }
                    )

                    indexed_count += 1

                except Exception as chunk_error:
                    logger.warning(
                        "Error indexing chunk error_type=%s error=%r",
                        type(chunk_error).__name__,
                        chunk_error,
                    )
                    continue

            # Store embeddings in Qdrant (batch)
            if qdrant_chunks:
                try:
                    qdrant_result = await self.qdrant_service.store_chunks_batch(qdrant_chunks)
                    if not qdrant_result.get("success"):
                        logger.warning(f"Qdrant storage partial failure: {qdrant_result}")
                except Exception as qdrant_error:
                    logger.error(f"Qdrant storage error: {qdrant_error}")

            return {
                "success": True,
                "document_id": document_id,
                "total_chunks": len(embedded_chunks),
                "chunks_indexed": indexed_count,
                "chunks_failed": len(embedded_chunks) - indexed_count,
            }

        except Exception as e:
            return {"success": False, "error": f"Indexing failed: {str(e)}", "chunks_indexed": 0}

    async def delete_document_from_index(self, document_id: str, tenant_id: str) -> Dict[str, Any]:
        """
        Remove a document and its chunks from the knowledge base.
        Deletes from both Appwrite and Qdrant.

        Args:
            document_id: Document ID to delete
            tenant_id: Tenant ID (replaces organization_id)

        Returns:
            Deletion result
        """
        try:
            # Delete from Appwrite
            supabase.table("knowledge_base_chunks").delete().eq("document_id", document_id).eq(
                "organization_id", tenant_id
            ).execute()

            # Delete from Qdrant
            await self.qdrant_service.delete_document_chunks(document_id=document_id, tenant_id=tenant_id)

            return {
                "success": True,
                "document_id": document_id,
                "message": "Document removed from index (Appwrite + Qdrant)",
            }

        except Exception as e:
            return {"success": False, "error": f"Failed to delete document: {str(e)}"}

    async def update_document_in_index(
        self, document_text: str, document_id: str, tenant_id: str, metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Update a document in the knowledge base.

        Args:
            document_text: Updated document text
            document_id: Document ID
            tenant_id: Tenant ID
            metadata: Updated metadata

        Returns:
            Update result
        """
        try:
            # Delete old version
            await self.delete_document_from_index(document_id, tenant_id)

            # Index new version
            result = await self.index_document(document_text, document_id, tenant_id, metadata)

            return result

        except Exception as e:
            return {"success": False, "error": f"Update failed: {str(e)}"}

    def _calculate_confidence(self, results: List[Dict[str, Any]]) -> str:
        """
        Calculate confidence level based on search results.

        Args:
            results: Search results with similarity scores

        Returns:
            Confidence level: 'high', 'medium', or 'low'
        """
        if not results:
            return "low"

        # Check top result similarity
        top_similarity = results[0].get("similarity_score", 0)

        if top_similarity >= 0.5:
            return "high"
        elif top_similarity >= 0.3:
            return "medium"
        else:
            return "low"

    async def get_knowledge_base_stats(self, organization_id: str) -> Dict[str, Any]:
        """
        Get statistics about the organization's knowledge base.

        Args:
            organization_id: Organization ID

        Returns:
            Knowledge base statistics
        """
        try:
            # Count documents
            docs_response = (
                supabase.table("knowledge_base_documents")
                .select("id", count="exact")
                .eq("organization_id", organization_id)
                .execute()
            )

            # Count chunks
            chunks_response = (
                supabase.table("knowledge_base_chunks")
                .select("id", count="exact")
                .eq("organization_id", organization_id)
                .execute()
            )

            total_docs = getattr(docs_response, "count", None) or 0
            total_chunks = getattr(chunks_response, "count", None) or 0

            return {
                "total_documents": total_docs,
                "total_chunks": total_chunks,
                "average_chunks_per_document": total_chunks / total_docs if total_docs > 0 else 0,
                "organization_id": organization_id,
            }

        except Exception as e:
            return {"error": str(e), "organization_id": organization_id}

    async def batch_search(self, queries: List[str], organization_id: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """
        Perform multiple searches in batch.

        Args:
            queries: List of search queries
            organization_id: Organization ID
            top_k: Results per query

        Returns:
            List of search results
        """
        try:
            tasks = [self.search_knowledge_base(q, organization_id, top_k) for q in queries]

            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Handle exceptions
            final_results: List[Dict[str, Any]] = []
            for i, result in enumerate(results):
                if isinstance(result, BaseException):
                    final_results.append({"success": False, "query": queries[i], "error": str(result), "results": []})
                else:
                    final_results.append(result)

            return final_results

        except Exception as e:
            return [{"success": False, "error": str(e), "results": []} for _ in queries]


rag_service = RAGService()
