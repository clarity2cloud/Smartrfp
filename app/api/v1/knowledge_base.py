import math
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    File,
    Form,
    HTTPException,
    UploadFile,
)

from app.core.database import supabase
from app.models.knowledge_base import KnowledgeBaseDocument
from app.utils.logger import logger

# Reused string literals (SonarQube python:S1192)
_LIT_ACCESS_DENIED = "Access denied"
_LIT_ACCESS_DENIED_TO_THIS_ORGANIZATION = "Access denied to this organization"

router = APIRouter(prefix="/knowledge-base", tags=["Knowledge Base"])

_PRIVATE_METADATA_KEYS = {"file_urls", "storage_paths", "file_url", "storage_path"}
_KB_STORAGE_BILLING_UNIT_BYTES = 100 * 1024 * 1024


def _public_doc(doc: Dict[str, Any]) -> Dict[str, Any]:
    public = dict(doc or {})
    metadata = public.get("metadata") or {}
    if isinstance(metadata, dict):
        public["metadata"] = {k: v for k, v in metadata.items() if k not in _PRIVATE_METADATA_KEYS}
    return public


async def process_document_indexing(
    file_content: bytes, filename: str, document_id: str, tenant_id: str, file_type: str
):
    """Background task to process document indexing"""
    try:
        from app.services.document_service import document_service
        from app.services.rag_service import rag_service

        logger.info(f"Starting background indexing for document {document_id}")

        extracted = await document_service.extract_text_from_file(file_content, filename)

        if extracted["success"] and extracted["text"]:
            indexing_result = await rag_service.index_document(
                document_text=extracted["text"],
                document_id=document_id,
                tenant_id=tenant_id,
                metadata={**extracted["metadata"], "title": filename, "file_type": file_type},
            )
            logger.info(f"Document {document_id} indexed: {indexing_result.get('chunks_indexed', 0)} chunks")
        else:
            logger.error(f"Text extraction failed for document {document_id}: {extracted.get('error')}")

    except Exception as e:
        logger.error(f"Background indexing failed for document {document_id}: {str(e)}")


@router.post("/upload", response_model=KnowledgeBaseDocument, response_model_exclude={"file_url"})
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
):
    try:
        tenant_id = "default"

        file_content = await file.read()
        file_size = len(file_content)

        from app.config import settings

        if file_size > settings.UPLOAD_MAX_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"File too large. Maximum size is {settings.UPLOAD_MAX_SIZE / 1024 / 1024:.0f}MB",
            )

        file_path = f"{tenant_id}/{file.filename}"

        try:
            supabase.storage.from_("documents").upload(file_path, file_content)
            file_url = supabase.storage.from_("documents").get_public_url(file_path)
        except Exception:
            file_url = f"https://placeholder.com/{file_path}"

        doc_data = {
            "organization_id": tenant_id,
            "title": file.filename,
            "file_url": file_url,
            "file_type": file.content_type,
            "uploaded_by": "system",
            "metadata": {"size": file_size},
        }

        res = supabase.table("knowledge_base_documents").insert(doc_data).execute()
        if not res.data:
            raise HTTPException(status_code=400, detail="Failed to save document metadata")

        document_record = res.data[0]
        document_id = document_record["id"]

        background_tasks.add_task(
            process_document_indexing,
            file_content,
            file.filename or "",
            document_id,
            tenant_id,
            file.content_type or "",
        )

        document_record["indexing_status"] = "pending"
        document_record["chunks_indexed"] = 0

        return _public_doc(document_record)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Knowledge Base error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/documents", response_model=List[KnowledgeBaseDocument], response_model_exclude={"file_url"})
async def list_documents():
    """List knowledge base documents."""
    try:
        effective_org_id = "default"

        res = supabase.table("knowledge_base_documents").select("*").eq("organization_id", effective_org_id).execute()

        filtered_docs = []
        for doc in res.data or []:
            metadata = doc.get("metadata") or {}
            if metadata.get("source") != "rfp_upload":
                filtered_docs.append(_public_doc(doc))

        logger.info(f"Found {len(filtered_docs)} documents (filtered RFPs) for org {effective_org_id}")
        return filtered_docs

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing documents: {str(e)}")
        logger.error(f"Knowledge Base error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.delete("/documents/{document_id}")
async def delete_document(
    document_id: str,
):
    try:
        doc = supabase.table("knowledge_base_documents").select("organization_id").eq("id", str(document_id)).execute()
        if not doc.data or doc.data[0]["organization_id"] != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        from app.services.rag_service import rag_service

        await rag_service.delete_document_from_index(document_id=str(document_id), tenant_id="default")

        supabase.table("knowledge_base_documents").delete().eq("id", str(document_id)).execute()
        return {"message": "Document deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Knowledge Base error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/documents/{document_id}/status")
async def get_document_indexing_status(
    document_id: str,
):
    """Check the indexing status of a document."""
    try:
        doc = supabase.table("knowledge_base_documents").select("*").eq("id", str(document_id)).execute()

        if not doc.data:
            raise HTTPException(status_code=404, detail="Document not found")

        document = doc.data[0]
        doc_org_id = document.get("organization_id")

        if doc_org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        chunks = (
            supabase.table("knowledge_base_chunks")
            .select("id", count="exact")
            .eq("document_id", str(document_id))
            .execute()
        )

        raw_count = getattr(chunks, "count", None)
        chunks_count = raw_count if raw_count is not None else (len(chunks.data) if chunks.data else 0)
        status = "completed" if chunks_count > 0 else "pending"

        return {
            "document_id": str(document_id),
            "title": document.get("title", "Untitled"),
            "indexing_status": status,
            "chunks_indexed": chunks_count,
            "file_size": document.get("metadata", {}).get("size", 0),
            "organization_id": doc_org_id,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Knowledge Base error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.post("/search")
async def search_knowledge_base(
    query: str,
    top_k: int = 5,
    min_similarity: Optional[float] = None,
    generate_answer: bool = True,
):
    """Search knowledge base using RAG semantic search."""
    try:
        effective_org_id = "default"

        from app.services.rag_service import rag_service

        result = await rag_service.search_knowledge_base(
            query=query,
            tenant_id=effective_org_id,
            top_k=top_k,
            min_similarity=min_similarity,
        )

        if generate_answer and result.get("success") and result.get("context"):
            from app.services.ai_service import ai_service

            # Deduplicate identical chunks before sending to LLM
            seen = set()
            unique_parts = []
            for part in result["context"].split("\n\n---\n\n"):
                key = part.strip()[:300]
                if key not in seen:
                    seen.add(key)
                    unique_parts.append(part)
            deduped_context = "\n\n---\n\n".join(unique_parts[:3])  # top 3 unique chunks
            answer = await ai_service.ask(question=query, context=deduped_context)

            return {"question": query, "answer": answer}

        return {"question": query, "answer": None}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Knowledge Base error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.post("/documents/{document_id}/reindex")
async def reindex_document(
    document_id: str,
):
    """Re-index a document (useful if initial indexing failed or for updates)."""
    try:
        doc = supabase.table("knowledge_base_documents").select("*").eq("id", str(document_id)).execute()
        if not doc.data or doc.data[0]["organization_id"] != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        document = doc.data[0]

        try:
            file_path = f"{document['organization_id']}/{document['title']}"
            file_data = supabase.storage.from_("documents").download(file_path)
        except Exception:
            raise HTTPException(status_code=404, detail="Document file not found in storage")

        from app.services.document_service import document_service
        from app.services.rag_service import rag_service

        extracted = await document_service.extract_text_from_file(file_data, document["title"])

        if not extracted["success"] or not extracted["text"]:
            raise HTTPException(status_code=400, detail=f"Text extraction failed: {extracted.get('error')}")

        indexing_result = await rag_service.update_document_in_index(
            document_text=extracted["text"],
            document_id=str(document_id),
            tenant_id="default",
            metadata={**extracted["metadata"], "title": document["title"], "file_type": document.get("file_type")},
        )

        return {"message": "Document re-indexed successfully", "document_id": str(document_id), **indexing_result}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Knowledge Base error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.post("/reindex-all")
async def reindex_all_documents():
    """
    Re-index ALL knowledge base documents using the current embedding model (2048-dim NVIDIA).
    """
    try:
        effective_org_id = "default"

        from app.services.document_service import document_service
        from app.services.rag_service import rag_service

        docs_res = (
            supabase.table("knowledge_base_documents").select("*").eq("organization_id", effective_org_id).execute()
        )

        org_docs = [d for d in (docs_res.data or []) if (d.get("metadata") or {}).get("source") != "rfp_upload"]

        total_docs = 0
        total_chunks = 0
        errors = []

        for doc in org_docs:
            doc_id = doc["id"]
            try:
                file_path = f"{effective_org_id}/{doc['title']}"
                file_data = supabase.storage.from_("documents").download(file_path)

                extracted = await document_service.extract_text_from_file(file_data, doc["title"])
                if not extracted["success"] or not extracted["text"]:
                    errors.append(f"{doc['title']}: text extraction failed")
                    continue

                result = await rag_service.update_document_in_index(
                    document_text=extracted["text"],
                    document_id=doc_id,
                    tenant_id=effective_org_id,
                    metadata={
                        **extracted["metadata"],
                        "title": doc["title"],
                        "file_type": doc.get("file_type"),
                    },
                )
                total_docs += 1
                total_chunks += result.get("chunks_indexed", 0)
                logger.info(f"Re-indexed {doc['title']}: {result.get('chunks_indexed', 0)} chunks")

            except Exception as e:
                errors.append(f"{doc.get('title', doc_id)}: {str(e)}")
                logger.error(f"Re-index failed for doc {doc_id}: {e}")

        return {
            "message": "Re-indexing complete",
            "documents_reindexed": total_docs,
            "total_chunks_created": total_chunks,
            "errors": errors,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Re-indexing error: {e}")
        raise HTTPException(status_code=500, detail="An error occurred during re-indexing")


@router.get("/stats")
async def get_knowledge_base_stats():
    """Get knowledge base statistics and storage information."""
    try:
        effective_org_id = "default"

        docs = supabase.table("knowledge_base_documents").select("*").eq("organization_id", effective_org_id).execute()

        documents = docs.data or []

        total_size = 0
        docs_by_type: Dict[str, Any] = {}

        for doc in documents:
            metadata = doc.get("metadata") or {}
            file_size = metadata.get("size") or metadata.get("file_size") or 0
            if isinstance(file_size, str):
                try:
                    file_size = int(file_size)
                except ValueError:
                    file_size = 0
            total_size += file_size

            file_type = doc.get("file_type", "unknown")
            if file_type not in docs_by_type:
                docs_by_type[file_type] = {"count": 0, "total_size": 0}
            docs_by_type[file_type]["count"] += 1
            docs_by_type[file_type]["total_size"] += file_size

        chunks = (
            supabase.table("knowledge_base_chunks")
            .select("id", count="exact")
            .eq("organization_id", effective_org_id)
            .execute()
        )

        total_chunks = getattr(chunks, "count", None) or 0

        return {
            "total_documents": len(documents),
            "total_size_bytes": total_size,
            "total_size_mb": round(total_size / (1024 * 1024), 2),
            "total_size_gb": round(total_size / (1024 * 1024 * 1024), 3),
            "total_chunks": total_chunks,
            "avg_chunks_per_document": round(total_chunks / len(documents), 2) if documents else 0,
            "documents_by_type": {
                ft: {
                    "count": stats["count"],
                    "total_size_bytes": stats["total_size"],
                    "total_size_mb": round(stats["total_size"] / (1024 * 1024), 2),
                }
                for ft, stats in docs_by_type.items()
            },
            "organization_id": effective_org_id,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Knowledge Base error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


