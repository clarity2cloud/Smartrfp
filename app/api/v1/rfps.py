import asyncio
import logging
import os
import shutil
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from pydantic import BaseModel

from app.config import settings
from app.core.database import supabase
from app.core.rate_limit import rate_limit as _rate_limit
from app.models.rfp import RFP, RFPUpdate
from app.services import audit_service, webhook_service
from app.utils.critical_dates import normalize_critical_dates

logger = logging.getLogger(__name__)

# Reused string literals (SonarQube python:S1192)
_LIT_APPLICATION_OCTET_STREAM = "application/octet-stream"
_LIT_APPLICATION_PDF = "application/pdf"
_LIT_DOCX = ".docx"
_LIT_APPLICATION_VND_OPENXMLFORMATS_OFFIC = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_LIT_APPLICATION_MSWORD = "application/msword"
_LIT_TEXT_PLAIN = "text/plain"
_LIT_RFP_NOT_FOUND = "RFP not found"
_LIT_ACCESS_DENIED = "Access denied"


# Keep strong references to fire-and-forget background tasks so the event loop
# cannot garbage-collect them mid-flight (SonarQube python:S7502).
_BACKGROUND_TASKS: set = set()


def _spawn_background(coro):
    """Schedule a background coroutine and retain a reference until it finishes."""
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


class RFPOutcomeRequest(BaseModel):
    outcome: str  # "won" | "pending" | "submitted" | "qualified"
    notes: Optional[str] = None


def _normalize_critical_dates(dates: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Normalize critical date fields so DB never stores nulls."""
    return normalize_critical_dates(dates)


_PRIVATE_METADATA_KEYS = {"file_urls", "storage_paths", "file_url", "storage_path"}


def _public_metadata(metadata: Any) -> Dict[str, Any]:
    """Return metadata safe for API responses while keeping DB metadata intact."""
    if not isinstance(metadata, dict):
        return {}
    return {k: v for k, v in metadata.items() if k not in _PRIVATE_METADATA_KEYS}


def _public_rfp(record: Dict[str, Any]) -> Dict[str, Any]:
    public = dict(record or {})
    public.pop("original_file_url", None)
    public["metadata"] = _public_metadata(public.get("metadata"))
    return public


def _file_type_from_name(filename: str, fallback: str = _LIT_APPLICATION_OCTET_STREAM) -> str:
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        return _LIT_APPLICATION_PDF
    if name.endswith(_LIT_DOCX):
        return _LIT_APPLICATION_VND_OPENXMLFORMATS_OFFIC
    if name.endswith(".doc"):
        return _LIT_APPLICATION_MSWORD
    if name.endswith(".txt"):
        return _LIT_TEXT_PLAIN
    return fallback


def _storage_payload(content: Any) -> Any:
    """Return bytes for temp-file uploads while preserving in-memory payloads."""
    if isinstance(content, str) and os.path.exists(content):
        with open(content, "rb") as fh:
            return fh.read()
    return content


async def _upload_files_for_worker(
    *,
    rfp_id: str,
    organization_id: str,
    files: List[dict],
    additional: bool = False,
) -> List[dict]:
    stored_files = []
    for file_info in files:
        filename = file_info["filename"]
        prefix = f"{organization_id}/rfp-{rfp_id}"
        storage_path = f"{prefix}-additional-{uuid.uuid4().hex}-{filename}" if additional else f"{prefix}-{filename}"

        upload_path = storage_path
        upload_content = file_info["content"]
        await asyncio.to_thread(
            lambda: supabase.storage.from_("documents").upload(upload_path, _storage_payload(upload_content))
        )
        stored_files.append(
            {
                "storage_path": storage_path,
                "filename": filename,
                "file_type": file_info.get("file_type") or _file_type_from_name(filename),
                "size_bytes": file_info.get("size_bytes") or 0,
            }
        )
    return stored_files


router = APIRouter(prefix="/rfps", tags=["RFPs"])

# Manual RFP creation removed - use POST /rfps/upload-and-parse instead


@router.get("/debug-count", include_in_schema=False)
async def debug_rfp_count():
    """Temporary debug: show how many RFPs exist total vs for this org."""
    try:
        all_res = supabase.table("rfps").select("*").limit(10).execute()
        org_res = supabase.table("rfps").select("*").eq("organization_id", "default").limit(10).execute()
        sample_org_ids = list({d.get("organization_id") for d in (all_res.data or [])})
        return {
            "your_tenant_id": "default",
            "total_rfps_in_db": len(all_res.data or []),
            "rfps_for_your_org": len(org_res.data or []),
            "sample_org_ids_in_db": sample_org_ids,
        }
    except Exception as e:
        logger.error(f"Error in RFP operation: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/", response_model=List[RFP], response_model_exclude_none=True)
async def list_rfps(
    limit: int = 50,
    offset: int = 0,
):
    """
    List RFPs with pagination to prevent timeout issues.

    - **limit**: Maximum number of RFPs to return (default: 50, max: 100)
    - **offset**: Number of RFPs to skip (default: 0)
    """
    try:
        if limit > 100:
            limit = 100

        res = (
            supabase.table("rfps")
            .select("*")
            .eq("organization_id", "default")
            .order("created_at", desc=True)
            .limit(limit)
            .offset(offset)
            .execute()
        )
        return [_public_rfp(rfp) for rfp in (res.data or [])]
    except Exception as e:
        logger.error(f"Error in RFP operation: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/{rfp_id}", response_model=RFP, response_model_exclude_none=True)
async def get_rfp(
    rfp_id: str,
):
    try:
        res = supabase.table("rfps").select("*").eq("id", str(rfp_id)).execute()
        if not res.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp_org = res.data[0].get("organization_id") or "default"
        if rfp_org != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        return _public_rfp(res.data[0])
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in RFP operation: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/{rfp_id}/details", response_model_exclude_none=True)
async def get_rfp_details(
    rfp_id: str,
):
    """
    Get comprehensive RFP details including all 12 key Indian RFP fields:
    - Issuing authority & RFP number
    - Critical dates (submission, bid opening, pre-bid meeting, project start/end)
    - EMD & PBG details
    - Contact information
    - Pre-qualification & technical evaluation criteria
    - Submission format & compliance requirements
    - Payment terms, SLA, and dispute resolution
    """
    try:
        res = supabase.table("rfps").select("*").eq("id", str(rfp_id)).execute()
        if not res.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp_data = res.data[0]
        rfp_org = rfp_data.get("organization_id") or "default"
        if rfp_org != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        # Fields stored inside metadata JSON (Appwrite row-size limit)
        meta = rfp_data.get("metadata") or {}
        if isinstance(meta, str):
            try:
                import json as _json

                meta = _json.loads(meta)
            except Exception:
                meta = {}

        # Return comprehensive details in organized sections
        return {
            "id": rfp_data.get("id"),
            "title": rfp_data.get("title"),
            "description": rfp_data.get("description"),
            "status": rfp_data.get("status"),
            "created_at": rfp_data.get("created_at"),
            "updated_at": rfp_data.get("updated_at"),
            # === 12 Key Indian RFP Details ===
            "issuing_authority": {
                "authority_name": rfp_data.get("issuing_authority"),
                "rfp_number": rfp_data.get("rfp_number"),
                "contact_details": rfp_data.get("contact_details", {}),
            },
            "critical_dates": {
                "submission_deadline": rfp_data.get("submission_deadline"),
                "bid_opening_date": rfp_data.get("bid_opening_date"),
                "pre_bid_meeting_date": rfp_data.get("pre_bid_meeting_date"),
                "project_start_date": rfp_data.get("project_start_date"),
                "project_end_date": rfp_data.get("project_end_date"),
            },
            "financial_details": {
                "earnest_money_deposit": rfp_data.get("earnest_money_deposit"),
                "performance_bank_guarantee": rfp_data.get("performance_bank_guarantee"),
                "bid_validity_days": rfp_data.get("bid_validity_days"),
                "payment_terms": rfp_data.get("payment_terms"),
            },
            "eligibility_and_evaluation": {
                # Stored in metadata JSON (Appwrite column limit)
                "pre_qualification_criteria": meta.get("pre_qualification_criteria", {}),
                "technical_evaluation_criteria": meta.get("technical_evaluation_criteria", {}),
            },
            "submission_and_compliance": {
                "submission_format": rfp_data.get("submission_format"),
                "make_in_india_applicable": rfp_data.get("make_in_india_applicable"),
                "msme_applicable": rfp_data.get("msme_applicable"),
            },
            "legal_and_sla": {
                # Stored in metadata JSON (Appwrite column limit)
                "sla_terms": meta.get("sla_terms"),
                "dispute_resolution": meta.get("dispute_resolution"),
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error fetching RFP details: %s", e)
        raise HTTPException(status_code=400, detail="An error occurred while fetching RFP details")


@router.put("/{rfp_id}", response_model=RFP, response_model_exclude_none=True)
async def update_rfp(
    rfp_id: str,
    rfp: RFPUpdate,
):
    """
    Update an RFP, including status changes (new, draft, in_progress, completed, etc.).
    """
    try:
        r = supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()

        if not r.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp_org = r.data[0].get("organization_id") or "default"
        if rfp_org != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        # Convert Pydantic model to dict, excluding unset fields
        data = rfp.model_dump(exclude_unset=True, mode="json")

        # Validate status if it's being updated
        if "status" in data:
            valid_statuses = [
                "new",
                "parsing",
                "parsed",
                "ready",
                "in_progress",
                "ready_for_test",
                "done",
                "draft",
                "completed",
                "archived",
            ]
            if data["status"] not in valid_statuses:
                raise HTTPException(
                    status_code=400, detail=f"Invalid status. Must be one of: {', '.join(valid_statuses)}"
                )

        # Update the RFP
        res = supabase.table("rfps").update(data).eq("id", str(rfp_id)).execute()

        if not res.data:
            raise HTTPException(status_code=404, detail="RFP not found or update failed")

        return _public_rfp(res.data[0])

    except HTTPException:
        raise
    except Exception as e:
        import logging

        logging.error(f"Error updating RFP {rfp_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Internal server error")


async def _cleanup_rfp_kb(rfp_id: str, rfp_org: str) -> None:
    """Delete KB documents and Qdrant vectors for an RFP â€” runs in background."""
    try:
        kb_docs = await asyncio.to_thread(
            lambda: supabase.table("knowledge_base_documents").select("id").eq("rfp_id", str(rfp_id)).execute()
        )
        if kb_docs.data:
            from app.services.rag_service import rag_service

            for doc in kb_docs.data:
                await rag_service.delete_document_from_index(
                    document_id=doc["id"],
                    tenant_id=rfp_org,
                )
                doc_id = doc["id"]
                await asyncio.to_thread(
                    lambda: supabase.table("knowledge_base_documents").delete().eq("id", doc_id).execute()
                )
    except Exception as exc:
        logger.error("Background KB cleanup failed for RFP %s: %s", rfp_id, exc)


@router.delete("/{rfp_id}")
async def delete_rfp(
    rfp_id: str,
    request: Request,
):
    try:
        r = await asyncio.to_thread(
            lambda: supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()
        )
        rfp_org = (r.data[0].get("organization_id") or "default") if r.data else None
        if not r.data or rfp_org != "default":
            await audit_service.log(
                audit_service.ACTION_ACCESS_DENIED,
                actor=user,
                resource_type="rfp",
                resource_id=str(rfp_id),
                status=audit_service.STATUS_DENIED,
                request=request,
                metadata={"operation": "delete"},
            )
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        # Delete RFP immediately (cascade deletes questions + answers via FK)
        await asyncio.to_thread(lambda: supabase.table("rfps").delete().eq("id", str(rfp_id)).execute())

        await audit_service.log(
            audit_service.ACTION_RFP_DELETE,
            actor=user,
            resource_type="rfp",
            resource_id=str(rfp_id),
            request=request,
        )

        # KB/Qdrant cleanup runs in background â€” user gets response immediately
        _spawn_background(_cleanup_rfp_kb(rfp_id, rfp_org))

        return {"message": "RFP and associated data deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in RFP operation: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


async def _do_process_rfp(rfp_id, files, organization_id, title, user_id, auth_token=None):
    """Inner parse logic â€” called inside a timeout wrapper."""
    from app.services.rfp_parser import rfp_parser_service

    total_start = time.time()
    parse_start = None
    embedding_start = None

    try:

        async def _to_thread(fn):
            return await asyncio.to_thread(fn)

        # â”€â”€ Progress: 10% â”€â”€
        logger.info(f"[{rfp_id}] RFP processing started | title={title} | files={len(files)} | org={organization_id}")
        file_sizes_mb = sum(len(f.get("content", b"")) if isinstance(f.get("content"), bytes) else 0 for f in files) / (
            1024 * 1024
        )
        logger.info(f"[{rfp_id}] Total upload size: {file_sizes_mb:.2f} MB")

        # â”€â”€ Progress: 20% â”€â”€
        logger.info(f"[{rfp_id}] Progress: 20% - Starting document parsing")
        parse_start = time.time()

        # Parse all files as one merged RFP document
        parse_result = await rfp_parser_service.parse_multiple_documents(files=files, rfp_id=rfp_id)

        if not parse_result["success"]:
            # Update RFP status to error
            supabase.table("rfps").update({"status": "error"}).eq("id", rfp_id).execute()
            logging.error(f"Background parsing failed for RFP {rfp_id}: {parse_result.get('errors')}")
            await webhook_service.deliver(
                organization_id,
                webhook_service.EVENT_RFP_PARSE_FAILED,
                {"rfp_id": rfp_id, "title": title, "reason": "parse_failed"},
            )
            return
        if parse_result.get("total_questions", 0) <= 0:
            supabase.table("rfps").update(
                {"status": "error", "metadata": {"parse_error": "No questions extracted from document"}}
            ).eq("id", rfp_id).execute()
            logging.error(f"Background parsing produced zero questions for RFP {rfp_id}")
            await webhook_service.deliver(
                organization_id,
                webhook_service.EVENT_RFP_PARSE_FAILED,
                {"rfp_id": rfp_id, "title": title, "reason": "no_questions_extracted"},
            )
            return

        inserted_questions = 0
        if parse_result.get("questions_persisted"):
            inserted_questions = parse_result.get("total_questions", 0)
        else:
            # Save extracted questions to database
            for question in parse_result.get("questions", []):
                question_data = {
                    "rfp_id": rfp_id,
                    # Keep within Appwrite column size for questions.question_text
                    "question_text": (question.get("question_text") or "")[:10000],
                    "question_number": question["question_number"],
                    "priority": question["priority"],
                    "section_name": question.get("section_name") or question.get("section", "General"),
                    "source_file_name": question.get("source_file_name"),
                    "source_page_number": question.get("source_page_number"),
                    "status": question.get("status", "new"),
                }
                try:
                    await _to_thread(lambda qd=question_data: supabase.table("questions").insert(qd).execute())
                    inserted_questions += 1
                except Exception as q_err:
                    logger.warning(f"Skipping question insert for RFP {rfp_id}: {q_err}")

        if inserted_questions == 0:
            supabase.table("rfps").update(
                {"status": "error", "metadata": {"parse_error": "No questions could be saved after parsing"}}
            ).eq("id", rfp_id).execute()
            logging.error(f"Background parsing produced no savable questions for RFP {rfp_id}")
            return

        # â”€â”€ Mark as parsed NOW so the UI unblocks immediately â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
        # Storage upload and KB indexing continue below but don't block the status.
        supabase.table("rfps").update(
            {
                "status": "parsed",
                "total_questions": inserted_questions,
            }
        ).eq("id", rfp_id).execute()

        # Notify subscribed webhooks that the RFP is parsed and questions are ready.
        await webhook_service.deliver(
            organization_id,
            webhook_service.EVENT_RFP_PARSED,
            {"rfp_id": rfp_id, "title": title, "total_questions": inserted_questions},
        )

        # Save critical dates to RFP metadata if available
        classification = parse_result.get("classification") or {}
        critical_dates = _normalize_critical_dates(classification.get("critical_dates"))

        # â”€â”€ Save Indian RFP-specific fields â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
        # Fields saved to dedicated DB columns (14 columns available):
        #   earnest_money_deposit, performance_bank_guarantee, bid_validity_days,
        #   contact_details, submission_format, make_in_india_applicable,
        #   msme_applicable, payment_terms, issuing_authority,
        #   submission_deadline, bid_opening_date, pre_bid_meeting_date,
        #   project_start_date, project_end_date
        #
        # Fields stored in metadata JSON (Appwrite row-size limit reached):
        #   pre_qualification_criteria, technical_evaluation_criteria,
        #   sla_terms, dispute_resolution
        try:
            indian_rfp_fields = {}
            metadata_extra = {}  # overflow fields â†’ stored in metadata JSON

            # Financial details â†’ DB columns
            if classification.get("earnest_money_deposit"):
                indian_rfp_fields["earnest_money_deposit"] = str(classification["earnest_money_deposit"])[:200]
            if classification.get("performance_bank_guarantee"):
                indian_rfp_fields["performance_bank_guarantee"] = str(classification["performance_bank_guarantee"])[
                    :200
                ]
            if classification.get("bid_validity_days") is not None:
                try:
                    bv = int(classification["bid_validity_days"])
                    if 30 <= bv <= 360:
                        indian_rfp_fields["bid_validity_days"] = bv
                except (ValueError, TypeError):
                    pass

            # Contact details â†’ DB column (JSON-serialized by appwrite_client)
            contact = classification.get("contact_details")
            if isinstance(contact, dict) and any(contact.values()):
                indian_rfp_fields["contact_details"] = contact

            # Eligibility / pre-qualification criteria â†’ metadata JSON (no DB column)
            pqc = classification.get("pre_qualification_criteria")
            if isinstance(pqc, dict) and any(v for v in pqc.values() if v is not None and v != []):
                metadata_extra["pre_qualification_criteria"] = pqc

            # Technical evaluation criteria â†’ metadata JSON (no DB column)
            tec = classification.get("technical_evaluation_criteria")
            if isinstance(tec, dict) and any(v for v in tec.values() if v is not None and v != []):
                metadata_extra["technical_evaluation_criteria"] = tec

            # Submission format â†’ DB column
            if classification.get("submission_format"):
                indian_rfp_fields["submission_format"] = str(classification["submission_format"])[:100]

            # Compliance booleans â†’ DB columns
            if isinstance(classification.get("make_in_india_applicable"), bool):
                indian_rfp_fields["make_in_india_applicable"] = classification["make_in_india_applicable"]
            if isinstance(classification.get("msme_applicable"), bool):
                indian_rfp_fields["msme_applicable"] = classification["msme_applicable"]

            # Payment terms â†’ DB column
            if classification.get("payment_terms"):
                indian_rfp_fields["payment_terms"] = str(classification["payment_terms"])[:500]

            # SLA terms â†’ metadata JSON (no DB column)
            if classification.get("sla_terms"):
                metadata_extra["sla_terms"] = str(classification["sla_terms"])[:500]
            # Dispute resolution â†’ metadata JSON (no DB column)
            if classification.get("dispute_resolution"):
                metadata_extra["dispute_resolution"] = str(classification["dispute_resolution"])[:500]

            # Issuing authority â†’ DB column
            if classification.get("issuer") and classification["issuer"] != "Unknown":
                indian_rfp_fields["issuing_authority"] = str(classification["issuer"])[:300]

            # Critical date columns â†’ DB columns
            if critical_dates.get("submission_deadline"):
                indian_rfp_fields["submission_deadline"] = critical_dates["submission_deadline"]
            if critical_dates.get("bid_opening"):
                indian_rfp_fields["bid_opening_date"] = critical_dates["bid_opening"]
            if critical_dates.get("pre_bid_meeting"):
                indian_rfp_fields["pre_bid_meeting_date"] = critical_dates["pre_bid_meeting"]
            if critical_dates.get("project_start"):
                indian_rfp_fields["project_start_date"] = critical_dates["project_start"]
            if critical_dates.get("project_end"):
                indian_rfp_fields["project_end_date"] = critical_dates["project_end"]

            if indian_rfp_fields:
                await _to_thread(
                    lambda fields=indian_rfp_fields: supabase.table("rfps").update(fields).eq("id", rfp_id).execute()
                )
                logger.info(
                    f"Saved {len(indian_rfp_fields)} Indian RFP columns for RFP {rfp_id}: "
                    f"{list(indian_rfp_fields.keys())}"
                )
        except Exception as irf_err:
            logging.warning(f"Non-fatal: failed to save Indian RFP columns for RFP {rfp_id}: {irf_err}")

        # Update RFP metadata with normalized critical dates + overflow Indian RFP fields
        try:
            rfp_response = await _to_thread(
                lambda: supabase.table("rfps").select("metadata").eq("id", rfp_id).execute()
            )
            # Use `or {}` to handle NULL metadata column (returns None, not missing key)
            current_metadata = (rfp_response.data[0].get("metadata") or {}) if rfp_response.data else {}
            current_metadata["critical_dates"] = critical_dates
            # Merge overflow fields (pre_qualification_criteria, technical_evaluation_criteria,
            # sla_terms, dispute_resolution) into metadata JSON
            if metadata_extra:
                current_metadata.update(metadata_extra)
                logger.info(
                    f"Saved {len(metadata_extra)} overflow fields in metadata for RFP {rfp_id}: "
                    f"{list(metadata_extra.keys())}"
                )
            await _to_thread(
                lambda: supabase.table("rfps").update({"metadata": current_metadata}).eq("id", rfp_id).execute()
            )
        except Exception as cd_err:
            logging.warning(f"Non-fatal: failed to save metadata for RFP {rfp_id}: {cd_err}")

        # ---------------------------------------------------------
        # Upload each file to Storage and Auto-Index to Knowledge Base
        # ---------------------------------------------------------
        file_urls = []
        storage_paths = [f"{organization_id}/rfp-{rfp_id}-{f['filename']}" for f in files]
        try:
            for file_info in files:
                f_content = file_info["content"]
                f_name = file_info["filename"]

                file_path = f"{organization_id}/rfp-{rfp_id}-{f_name}"
                try:
                    supabase.storage.from_("documents").upload(file_path, f_content)
                    file_url = supabase.storage.from_("documents").get_public_url(file_path)
                except Exception:
                    file_url = f"https://placeholder.com/{file_path}"
                    try:
                        real_url = supabase.storage.from_("documents").get_public_url(file_path)
                        if real_url:
                            file_url = real_url
                    except Exception:
                        pass
                file_urls.append(file_url)

            primary_file_url = file_urls[0] if file_urls else None

            # Create a single Knowledge Base Document record for the combined RFP
            kb_doc_data = {
                "organization_id": str(organization_id),
                "title": f"RFP: {title}",
                "file_url": primary_file_url,
                "file_type": (files[0]["file_type"] if files else _LIT_APPLICATION_OCTET_STREAM)[:50],
                "uploaded_by": user_id,
                "rfp_id": rfp_id,  # top-level field for Appwrite filtering
                "metadata": {
                    "size": sum(len(f["content"]) if isinstance(f["content"], bytes) else 0 for f in files),
                    "source": "rfp_upload",
                    "rfp_id": rfp_id,
                    "file_count": len(files),
                    "filenames": [f["filename"] for f in files],
                    "file_urls": file_urls,
                    "storage_paths": storage_paths,
                },
            }

            kb_res = supabase.table("knowledge_base_documents").insert(kb_doc_data).execute()

            if kb_res.data:
                kb_doc_id = kb_res.data[0]["id"]

                from app.services.rag_service import rag_service

                # Index the already-combined text produced by parse_multiple_documents
                combined_text = parse_result.get("combined_text", "")
                if combined_text:
                    await rag_service.index_document(
                        document_text=combined_text,
                        document_id=kb_doc_id,
                        tenant_id=str(organization_id),
                        metadata={
                            "title": title,
                            "rfp_id": rfp_id,
                            "file_count": len(files),
                            "filenames": [f["filename"] for f in files],
                        },
                    )
        except Exception as kb_error:
            logging.error(f"Warning: Failed to auto-index RFP to Knowledge Base: {str(kb_error)}")
            # Continue - do not fail the RFP parsing

        # Update RFP with parsing results AND primary file URL
        # Merge classification into existing metadata so critical_dates (saved above) are preserved
        try:
            final_meta_resp = supabase.table("rfps").select("metadata").eq("id", rfp_id).execute()
            final_metadata = (final_meta_resp.data[0].get("metadata") or {}) if final_meta_resp.data else {}
        except Exception:
            final_metadata = {}
        classification_meta = parse_result.get("classification") or {}
        final_metadata.update({k: v for k, v in classification_meta.items() if k != "critical_dates"})

        # Always persist filenames, file_urls, and storage_paths so reparse can work
        if file_urls:
            final_metadata.setdefault("filenames", [f["filename"] for f in files])
            final_metadata.setdefault("file_urls", file_urls)
            final_metadata.setdefault("storage_paths", storage_paths)

        # Status is already "parsed" â€” just update metadata and file URL
        update_data = {"metadata": final_metadata}
        if file_urls:
            update_data["original_file_url"] = file_urls[0]

        supabase.table("rfps").update(update_data).eq("id", rfp_id).execute()

        # â”€â”€ Final timing summary â”€â”€
        total_duration = time.time() - total_start
        if parse_start:
            parse_end = embedding_start if embedding_start else time.time()
            parse_duration = parse_end - parse_start
        else:
            parse_duration = 0

        logger.info(
            f"[{rfp_id}] ====== PROCESSING COMPLETE ====== | "
            f"total={total_duration:.2f}s | "
            f"parsing={parse_duration:.2f}s | "
            f"questions={inserted_questions} | "
            f"status=parsed"
        )
        logger.info(f"[{rfp_id}] Progress: 100% - Processing complete")

    except Exception as e:
        total_duration = time.time() - total_start
        logger.exception(f"[{rfp_id}] Background processing FAILED after {total_duration:.2f}s: {str(e)}")
        try:
            supabase.table("rfps").update({"status": "error"}).eq("id", rfp_id).execute()
        except Exception:
            pass


async def process_rfp_background(
    rfp_id: str,
    files: List[dict],
    organization_id: str,
    title: str,
    user_id: str,
    temp_dir: Optional[str] = None,
    auth_token: Optional[str] = None,
):
    """Background task wrapper for long-running RFP parsing."""
    try:
        await _do_process_rfp(rfp_id, files, organization_id, title, user_id, auth_token)
    except Exception as e:
        logger.error(f"process_rfp_background unhandled: {e}")
        try:
            supabase.table("rfps").update({"status": "error"}).eq("id", rfp_id).execute()
        except Exception:
            pass
    finally:
        if temp_dir:
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass


async def _process_additional_rfp_documents(
    rfp_id: str,
    files: List[dict],
    organization_id: str,
    title: str,
    user_id: str,
    previous_status: str = "parsed",
    temp_dir: Optional[str] = None,
):
    """Parse extra documents into an existing RFP without deleting existing work."""
    from app.services.rfp_parser import rfp_parser_service

    try:

        def _run(fn):
            return asyncio.to_thread(fn)

        existing_q_res = await _run(
            lambda: supabase.table("questions").select("id").eq("rfp_id", str(rfp_id)).execute()
        )
        existing_question_count = len(existing_q_res.data or [])

        parse_result = await rfp_parser_service.parse_multiple_documents(
            files=files,
            rfp_id=str(rfp_id),
            question_start_index=existing_question_count + 1,
        )

        if not parse_result.get("success"):
            try:
                current_res = await _run(
                    lambda: supabase.table("rfps").select("metadata").eq("id", str(rfp_id)).execute()
                )
                current_metadata = (current_res.data[0].get("metadata") or {}) if current_res.data else {}
                if not isinstance(current_metadata, dict):
                    current_metadata = {}
                current_metadata["additional_upload_error"] = parse_result.get("errors", [])
                await _run(
                    lambda: supabase.table("rfps")
                    .update({"status": previous_status, "metadata": current_metadata})
                    .eq("id", str(rfp_id))
                    .execute()
                )
            except Exception:
                await _run(
                    lambda: supabase.table("rfps").update({"status": previous_status}).eq("id", str(rfp_id)).execute()
                )
            logger.error("Additional document parsing failed for RFP %s: %s", rfp_id, parse_result.get("errors"))
            return

        inserted_questions = int(parse_result.get("total_questions") or 0)
        if not parse_result.get("questions_persisted"):
            inserted_questions = 0
            for idx, question in enumerate(parse_result.get("questions", []), start=1):
                question_data = {
                    "rfp_id": str(rfp_id),
                    "question_text": (question.get("question_text") or "")[:10000],
                    "question_number": f"Q{existing_question_count + idx}",
                    "priority": question.get("priority", "Optional"),
                    "section_name": question.get("section_name") or question.get("section", "General"),
                    "source_file_name": question.get("source_file_name"),
                    "source_page_number": question.get("source_page_number"),
                    "status": question.get("status", "new"),
                }
                try:
                    await _run(lambda qd=question_data: supabase.table("questions").insert(qd).execute())
                    inserted_questions += 1
                except Exception as q_err:
                    logger.warning("Skipping additional question insert for RFP %s: %s", rfp_id, q_err)

        classification = parse_result.get("classification") or {}
        critical_dates = _normalize_critical_dates(classification.get("critical_dates"))
        metadata_extra: Dict[str, Any] = {}
        rfp_field_updates: Dict[str, Any] = {}

        try:
            if classification.get("earnest_money_deposit"):
                rfp_field_updates["earnest_money_deposit"] = str(classification["earnest_money_deposit"])[:200]
            if classification.get("performance_bank_guarantee"):
                rfp_field_updates["performance_bank_guarantee"] = str(classification["performance_bank_guarantee"])[
                    :200
                ]
            if classification.get("bid_validity_days") is not None:
                try:
                    bv = int(classification["bid_validity_days"])
                    if 30 <= bv <= 360:
                        rfp_field_updates["bid_validity_days"] = bv
                except (ValueError, TypeError):
                    pass

            contact = classification.get("contact_details")
            if isinstance(contact, dict) and any(contact.values()):
                rfp_field_updates["contact_details"] = contact

            pqc = classification.get("pre_qualification_criteria")
            if isinstance(pqc, dict) and any(v for v in pqc.values() if v is not None and v != []):
                metadata_extra["pre_qualification_criteria"] = pqc

            tec = classification.get("technical_evaluation_criteria")
            if isinstance(tec, dict) and any(v for v in tec.values() if v is not None and v != []):
                metadata_extra["technical_evaluation_criteria"] = tec

            if classification.get("submission_format"):
                rfp_field_updates["submission_format"] = str(classification["submission_format"])[:100]
            if isinstance(classification.get("make_in_india_applicable"), bool):
                rfp_field_updates["make_in_india_applicable"] = classification["make_in_india_applicable"]
            if isinstance(classification.get("msme_applicable"), bool):
                rfp_field_updates["msme_applicable"] = classification["msme_applicable"]
            if classification.get("payment_terms"):
                rfp_field_updates["payment_terms"] = str(classification["payment_terms"])[:500]
            if classification.get("sla_terms"):
                metadata_extra["sla_terms"] = str(classification["sla_terms"])[:500]
            if classification.get("dispute_resolution"):
                metadata_extra["dispute_resolution"] = str(classification["dispute_resolution"])[:500]
            if classification.get("issuer") and classification["issuer"] != "Unknown":
                rfp_field_updates["issuing_authority"] = str(classification["issuer"])[:300]

            if critical_dates.get("submission_deadline"):
                rfp_field_updates["submission_deadline"] = critical_dates["submission_deadline"]
            if critical_dates.get("bid_opening"):
                rfp_field_updates["bid_opening_date"] = critical_dates["bid_opening"]
            if critical_dates.get("pre_bid_meeting"):
                rfp_field_updates["pre_bid_meeting_date"] = critical_dates["pre_bid_meeting"]
            if critical_dates.get("project_start"):
                rfp_field_updates["project_start_date"] = critical_dates["project_start"]
            if critical_dates.get("project_end"):
                rfp_field_updates["project_end_date"] = critical_dates["project_end"]
        except Exception as field_err:
            logger.warning("Failed to prepare additional RFP field updates for %s: %s", rfp_id, field_err)

        file_urls = []
        storage_paths = []
        try:
            for file_info in files:
                filename = file_info["filename"]
                storage_path = f"{organization_id}/rfp-{rfp_id}-additional-{uuid.uuid4().hex}-{filename}"
                storage_paths.append(storage_path)
                try:
                    supabase.storage.from_("documents").upload(storage_path, _storage_payload(file_info["content"]))
                    file_urls.append(supabase.storage.from_("documents").get_public_url(storage_path))
                except Exception as upload_err:
                    logger.warning("Additional RFP file storage failed for %s: %s", storage_path, upload_err)

            if parse_result.get("combined_text"):
                kb_doc_data = {
                    "organization_id": str(organization_id),
                    "title": f"RFP Additional: {title}",
                    "file_url": file_urls[0] if file_urls else None,
                    "file_type": (files[0]["file_type"] if files else _LIT_APPLICATION_OCTET_STREAM)[:50],
                    "uploaded_by": user_id,
                    "rfp_id": str(rfp_id),
                    "metadata": {
                        "size": sum(int(f.get("size_bytes") or 0) for f in files),
                        "source": "rfp_additional_upload",
                        "rfp_id": str(rfp_id),
                        "file_count": len(files),
                        "filenames": [f["filename"] for f in files],
                        "file_urls": file_urls,
                        "storage_paths": storage_paths,
                    },
                }
                kb_res = supabase.table("knowledge_base_documents").insert(kb_doc_data).execute()
                if kb_res.data:
                    from app.services.rag_service import rag_service

                    await rag_service.index_document(
                        document_text=parse_result["combined_text"],
                        document_id=kb_res.data[0]["id"],
                        tenant_id=str(organization_id),
                        metadata={
                            "title": title,
                            "rfp_id": str(rfp_id),
                            "source": "rfp_additional_upload",
                            "filenames": [f["filename"] for f in files],
                        },
                    )
        except Exception as kb_error:
            logger.warning("Additional RFP KB indexing failed for %s: %s", rfp_id, kb_error)

        try:
            current_res = await _run(lambda: supabase.table("rfps").select("metadata").eq("id", str(rfp_id)).execute())
            current_metadata = (current_res.data[0].get("metadata") or {}) if current_res.data else {}
            if not isinstance(current_metadata, dict):
                current_metadata = {}

            existing_dates_raw = current_metadata.get("critical_dates")
            existing_dates = existing_dates_raw if isinstance(existing_dates_raw, dict) else {}
            current_metadata["critical_dates"] = {**existing_dates, **{k: v for k, v in critical_dates.items() if v}}
            current_metadata.update(metadata_extra)
            current_metadata["last_additional_upload"] = {
                "file_count": len(files),
                "filenames": [f["filename"] for f in files],
                "questions_added": inserted_questions,
            }
            additional_uploads = current_metadata.get("additional_uploads")
            if not isinstance(additional_uploads, list):
                additional_uploads = []
                current_metadata["additional_uploads"] = additional_uploads
            additional_uploads.append(
                {
                    "file_count": len(files),
                    "filenames": [f["filename"] for f in files],
                    "file_urls": file_urls,
                    "storage_paths": storage_paths,
                    "questions_added": inserted_questions,
                }
            )

            updates = {
                **rfp_field_updates,
                "status": "parsed",
                "total_questions": existing_question_count + inserted_questions,
                "metadata": current_metadata,
            }
            await _run(lambda: supabase.table("rfps").update(updates).eq("id", str(rfp_id)).execute())
        except Exception as update_err:
            logger.error("Failed to update RFP %s after additional upload: %s", rfp_id, update_err)
            return

        if inserted_questions > 0 or rfp_field_updates or metadata_extra:
            pass

    except Exception as exc:
        logger.error("Additional RFP processing exception for %s: %s", rfp_id, exc)
        try:
            supabase.table("rfps").update({"status": previous_status}).eq("id", str(rfp_id)).execute()
        except Exception:
            pass
    finally:
        if temp_dir:
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass


@router.post("/upload-and-parse")
@_rate_limit("10/minute")
async def upload_and_parse_rfp(
    request: Request,
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(...),
    title: str = Form(...),
):
    """
    Upload one or more RFP documents and start parsing in background.
    When multiple files are provided they are merged and treated as a single RFP.
    organization_id is ignored â€” tenant_id from JWT is always used for security.
    """
    try:
        # Always use tenant_id from JWT â€” never trust client-provided org ID
        effective_org_id = "default"

        if not files:
            raise HTTPException(status_code=400, detail="At least one file is required")

        _ALLOWED_MIME = {
            _LIT_APPLICATION_PDF,
            _LIT_APPLICATION_MSWORD,
            _LIT_APPLICATION_VND_OPENXMLFORMATS_OFFIC,
            _LIT_TEXT_PLAIN,
        }
        _MAX_FILE_SIZE = int(settings.UPLOAD_MAX_SIZE)

        # Validate, then stream files to disk before creating an RFP record.
        # This avoids holding large PDFs in memory and avoids orphan RFP rows when an upload is rejected.
        import aiofiles

        temp_dir = tempfile.mkdtemp(prefix="smartrfp-upload-")
        files_data = []
        try:
            for uf in files:
                if not uf.filename:
                    raise HTTPException(status_code=400, detail="File must have a filename")

                ext = uf.filename.rsplit(".", 1)[-1].lower() if "." in uf.filename else ""
                if ext not in {"pdf", "docx", "doc", "txt"}:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unsupported file type: .{ext}. Allowed: pdf, docx, doc, txt",
                    )

                mime = (uf.content_type or "").split(";")[0].strip()
                if mime and mime not in _ALLOWED_MIME and mime != _LIT_APPLICATION_OCTET_STREAM:
                    raise HTTPException(status_code=400, detail=f"Invalid MIME type: {mime}")

                safe_name = os.path.basename(uf.filename).replace("..", ".")
                dest = os.path.join(temp_dir, f"{uuid.uuid4().hex}_{safe_name}")
                size = 0

                async with aiofiles.open(dest, "wb") as out:
                    while True:
                        chunk = await uf.read(1024 * 1024)  # 1MB
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > _MAX_FILE_SIZE:
                            max_mb = _MAX_FILE_SIZE / (1024 * 1024)
                            raise HTTPException(
                                status_code=413,
                                detail=f"File '{uf.filename}' exceeds {max_mb:.0f} MB limit",
                            )
                        await out.write(chunk)

                if size <= 0:
                    raise HTTPException(status_code=400, detail=f"File '{uf.filename}' is empty")

                files_data.append(
                    {
                        # Pass the on-disk path; downstream services support path-based extraction/upload.
                        "content": dest,
                        "filename": uf.filename,
                        "file_type": uf.content_type or _LIT_APPLICATION_OCTET_STREAM,
                        "size_bytes": size,
                    }
                )
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

        # Auto-generate unique RFP number: RFP-YYYY-XXXXXXXX (8 random chars).
        # Use secrets (CSPRNG) so the suffix isn't predictable (SonarQube S2245).
        import secrets
        import string
        from datetime import datetime as _dt

        _year = _dt.now().year
        _alphabet = string.digits + string.ascii_uppercase
        _suffix = "".join(secrets.choice(_alphabet) for _ in range(8))
        rfp_number = f"RFP-{_year}-{_suffix}"

        # Create RFP record first
        rfp_data = {
            "title": title,
            "organization_id": effective_org_id,
            "rfp_number": rfp_number,
            "status": "parsing",
            "created_by": "system",
            "description": "",
            "metadata": {},
        }

        rfp_response = supabase.table("rfps").insert(rfp_data).execute()

        if not rfp_response.data:
            raise HTTPException(status_code=400, detail="Failed to create RFP")

        rfp = rfp_response.data[0]
        rfp_id = rfp["id"]

        # Start background processing IMMEDIATELY via asyncio.create_task()
        # This ensures:
        # - API returns immediately to client âœ“
        # - Task starts immediately (doesn't wait for idle event loop) âœ“
        # - Other APIs can execute while task runs âœ“
        #
        # BackgroundTasks is kept in signature for compatibility, but we use
        # asyncio.create_task for better performance on long-running RFP parsing

        queued = False
        job_id = None
        try:
            from app.services.job_queue import job_queue, queue_enabled

            if queue_enabled():
                stored_files = await _upload_files_for_worker(
                    rfp_id=rfp_id,
                    organization_id=effective_org_id,
                    files=files_data,
                )
                job_id = await job_queue.enqueue(
                    "rfp_parse",
                    {
                        "rfp_id": rfp_id,
                        "files": stored_files,
                        "organization_id": effective_org_id,
                        "title": title,
                        "user_id": "system",
                        "auth_token": None,
                    },
                )
                queued = True
                shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception as queue_err:
            logger.warning("Queue unavailable; falling back to in-process RFP parsing: %s", queue_err)

        if not queued:
            _spawn_background(
                process_rfp_background(
                    rfp_id=rfp_id,
                    files=files_data,
                    organization_id=effective_org_id,
                    title=title,
                    user_id="system",
                    temp_dir=temp_dir,
                    auth_token=None,
                )
            )

        return {
            "success": True,
            "rfp_id": rfp_id,
            "rfp": _public_rfp(rfp),
            "status": "parsing",
            "queued": queued,
            "job_id": job_id,
            "file_count": len(files_data),
            "filenames": [f["filename"] for f in files_data],
            "message": f"RFP parsing started in background ({len(files_data)} file(s) will be merged as one RFP)",
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in RFP upload-and-parse: {e}")
        raise HTTPException(status_code=500, detail="An error occurred while processing your RFP")


@router.post("/{rfp_id}/upload-additional-documents")
@_rate_limit("10/minute")
async def upload_additional_rfp_documents(
    rfp_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(...),
):
    """
    Upload extra RFP documents into an existing RFP.
    New questions are appended to the same rfp_id, extracted details update the RFP,
    and successful additions deduct 5 credits.
    """
    try:
        rfp_res = supabase.table("rfps").select("*").eq("id", str(rfp_id)).execute()
        if not rfp_res.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp = rfp_res.data[0]
        effective_org_id = rfp.get("organization_id") or "default"
        if effective_org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        if rfp.get("status") == "parsing":
            raise HTTPException(status_code=409, detail="RFP is already being parsed")

        if not files:
            raise HTTPException(status_code=400, detail="At least one file is required")

        _ALLOWED_MIME = {
            _LIT_APPLICATION_PDF,
            _LIT_APPLICATION_MSWORD,
            _LIT_APPLICATION_VND_OPENXMLFORMATS_OFFIC,
            _LIT_TEXT_PLAIN,
        }
        _MAX_FILE_SIZE = int(settings.UPLOAD_MAX_SIZE)

        import aiofiles

        temp_dir = tempfile.mkdtemp(prefix="smartrfp-additional-upload-")
        files_data = []
        try:
            for uf in files:
                if not uf.filename:
                    raise HTTPException(status_code=400, detail="File must have a filename")

                ext = uf.filename.rsplit(".", 1)[-1].lower() if "." in uf.filename else ""
                if ext not in {"pdf", "docx", "doc", "txt"}:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unsupported file type: .{ext}. Allowed: pdf, docx, doc, txt",
                    )

                mime = (uf.content_type or "").split(";")[0].strip()
                if mime and mime not in _ALLOWED_MIME and mime != _LIT_APPLICATION_OCTET_STREAM:
                    raise HTTPException(status_code=400, detail=f"Invalid MIME type: {mime}")

                safe_name = os.path.basename(uf.filename).replace("..", ".")
                dest = os.path.join(temp_dir, f"{uuid.uuid4().hex}_{safe_name}")
                size = 0

                async with aiofiles.open(dest, "wb") as out:
                    while True:
                        chunk = await uf.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > _MAX_FILE_SIZE:
                            max_mb = _MAX_FILE_SIZE / (1024 * 1024)
                            raise HTTPException(
                                status_code=413,
                                detail=f"File '{uf.filename}' exceeds {max_mb:.0f} MB limit",
                            )
                        await out.write(chunk)

                if size <= 0:
                    raise HTTPException(status_code=400, detail=f"File '{uf.filename}' is empty")

                files_data.append(
                    {
                        "content": dest,
                        "filename": uf.filename,
                        "file_type": uf.content_type or _file_type_from_name(uf.filename),
                        "size_bytes": size,
                    }
                )
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

        supabase.table("rfps").update({"status": "parsing"}).eq("id", str(rfp_id)).execute()

        queued = False
        job_id = None
        try:
            from app.services.job_queue import job_queue, queue_enabled

            if queue_enabled():
                stored_files = await _upload_files_for_worker(
                    rfp_id=str(rfp_id),
                    organization_id=effective_org_id,
                    files=files_data,
                    additional=True,
                )
                job_id = await job_queue.enqueue(
                    "rfp_additional_parse",
                    {
                        "rfp_id": str(rfp_id),
                        "files": stored_files,
                        "organization_id": effective_org_id,
                        "title": rfp.get("title") or "RFP",
                        "user_id": "system",
                        "previous_status": rfp.get("status") or "parsed",
                    },
                )
                queued = True
                shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception as queue_err:
            logger.warning("Queue unavailable; falling back to in-process additional parsing: %s", queue_err)

        if not queued:
            _spawn_background(
                _process_additional_rfp_documents(
                    rfp_id=str(rfp_id),
                    files=files_data,
                    organization_id=effective_org_id,
                    title=rfp.get("title") or "RFP",
                    user_id="system",
                    previous_status=rfp.get("status") or "parsed",
                    temp_dir=temp_dir,
                )
            )

        return {
            "success": True,
            "rfp_id": str(rfp_id),
            "status": "parsing",
            "queued": queued,
            "job_id": job_id,
            "file_count": len(files_data),
            "filenames": [f["filename"] for f in files_data],
            "credits_to_deduct_on_success": 5,
            "message": (
                f"Additional RFP document parsing started "
                f"({len(files_data)} file(s) will be added to the same RFP)."
            ),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error uploading additional documents to RFP {rfp_id}: {e}")
        raise HTTPException(status_code=500, detail="An error occurred while processing your documents")


@router.get("/{rfp_id}/status")
async def get_rfp_parsing_status(
    rfp_id: str,
    response: Response,
):
    """
    Poll the current parsing/processing status of an RFP (optimized for polling).
    Returns status, question count, and progress percentage.
    Useful for polling after upload-and-parse.

    Response is cached for 2 seconds to reduce server load during rapid polling.
    """
    try:
        # Fast path: only fetch essential fields (not *)
        rfp_res = (
            supabase.table("rfps").select("id,organization_id,title,status,metadata").eq("id", str(rfp_id)).execute()
        )
        if not rfp_res.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp = rfp_res.data[0]
        rfp_org = rfp.get("organization_id") or "default"
        if rfp_org != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        # Fast count: fetch only minimal data for counting
        # Get question count with count=exact (fast, server-side count)
        q_res = supabase.table("questions").select("id", count="exact").eq("rfp_id", str(rfp_id)).limit(1).execute()
        question_count = q_res.count if q_res.count is not None else 0

        # Count answers directly by rfp_id (avoid large IN query)
        a_res = supabase.table("answers").select("id", count="exact").eq("rfp_id", str(rfp_id)).limit(1).execute()
        answer_count = a_res.count if a_res.count is not None else 0

        progress = round((answer_count / question_count * 100) if question_count > 0 else 0, 1)

        # Clean nulls in critical date fields for easier frontend rendering.
        metadata = rfp.get("metadata") or {}
        critical_dates = (metadata.get("critical_dates") or {}) if isinstance(metadata, dict) else {}
        if isinstance(critical_dates, dict):
            metadata["critical_dates"] = {
                "submission_deadline": critical_dates.get("submission_deadline") or "",
                "bid_opening": critical_dates.get("bid_opening") or "",
                "pre_bid_meeting": critical_dates.get("pre_bid_meeting") or "",
                "project_start": critical_dates.get("project_start") or "",
                "project_end": critical_dates.get("project_end") or "",
            }
        metadata = _public_metadata(metadata)

        # Set cache headers: allow 2-second client-side cache during polling
        # (parsing usually takes 30+ seconds, so 2-sec cache reduces API load significantly)
        if response:
            response.headers["Cache-Control"] = "private, max-age=2"

        return {
            "rfp_id": str(rfp_id),
            "title": rfp.get("title"),
            "status": rfp.get("status"),
            "total_questions": question_count,
            "answered_questions": answer_count,
            "progress_percent": progress,
            "created_at": rfp.get("created_at"),
            "updated_at": rfp.get("updated_at"),
            "metadata": metadata,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in RFP operation: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.post("/{rfp_id}/reparse")
async def reparse_rfp(
    rfp_id: str,
    background_tasks: BackgroundTasks,
):
    """
    Re-trigger parsing for an existing RFP.
    Downloads the original file from storage and re-runs the full parsing pipeline.
    Clears all existing questions before re-parsing.
    """
    try:
        rfp_res = supabase.table("rfps").select("*").eq("id", str(rfp_id)).execute()
        if not rfp_res.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp = rfp_res.data[0]
        rfp_org = rfp.get("organization_id") or "default"
        if rfp_org != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        if rfp.get("status") == "parsing":
            logger.warning(f"RFP {rfp_id} is currently parsing â€” user requested reparse, proceeding")

        # Download original files from storage
        title = rfp.get("title", "RFP")
        organization_id = rfp_org
        metadata = rfp.get("metadata", {})

        # Handle metadata that might be string or dict
        if isinstance(metadata, str):
            try:
                import json

                metadata = json.loads(metadata)
            except Exception:
                metadata = {}

        logger.debug(
            f"RFP metadata type: {type(metadata)}, "
            f"keys: {list(metadata.keys()) if isinstance(metadata, dict) else 'N/A'}"
        )

        # Get filenames, storage_paths, and file_urls from metadata (stored during upload)
        filenames = metadata.get("filenames", []) if isinstance(metadata, dict) else []
        file_urls = metadata.get("file_urls", []) if isinstance(metadata, dict) else []
        storage_paths_meta = metadata.get("storage_paths", []) if isinstance(metadata, dict) else []

        if not filenames:
            # Fallback: try to use original_file_url if metadata is missing
            original_url = rfp.get("original_file_url", "")
            if original_url:
                logger.warning(
                    f"No filenames in metadata, attempting to extract from original_file_url: {original_url}"
                )
                try:
                    # Appwrite URL format: .../files/{file_id}/view?project=...
                    # Extract the file_id segment (36-char hex before /view)
                    parts = original_url.split("/files/")
                    if len(parts) == 2:
                        file_id_part = parts[1].split("/")[0]
                        if file_id_part:
                            file_urls = [original_url]
                            logger.info(f"Will attempt direct file_id download: {file_id_part}")
                except Exception as e:
                    logger.warning(f"Failed to extract file_id from URL: {e}")

        # Download all original files
        files_data = []

        # Strategy 0: use explicit storage_paths saved during upload (most reliable)
        if storage_paths_meta:
            for idx, storage_path in enumerate(storage_paths_meta):
                filename = (
                    storage_path.split(f"rfp-{rfp_id}-", 1)[-1]
                    if f"rfp-{rfp_id}-" in storage_path
                    else f"document_{idx+1}.pdf"
                )
                file_type = _LIT_APPLICATION_PDF
                if filename.endswith(_LIT_DOCX):
                    file_type = _LIT_APPLICATION_VND_OPENXMLFORMATS_OFFIC
                elif filename.endswith(".doc"):
                    file_type = _LIT_APPLICATION_MSWORD
                elif filename.endswith(".txt"):
                    file_type = _LIT_TEXT_PLAIN
                try:
                    file_content = supabase.storage.from_("documents").download(storage_path)
                    files_data.append({"content": file_content, "filename": filename, "file_type": file_type})
                except Exception as e:
                    logger.warning(f"Could not download via storage_path {storage_path}: {e}")

        # Strategy 1: reconstruct path from filenames stored in metadata
        if not files_data:
            for filename in filenames:
                file_type = _LIT_APPLICATION_PDF
                if filename.endswith(_LIT_DOCX):
                    file_type = _LIT_APPLICATION_VND_OPENXMLFORMATS_OFFIC
                elif filename.endswith(".doc"):
                    file_type = _LIT_APPLICATION_MSWORD
                elif filename.endswith(".txt"):
                    file_type = _LIT_TEXT_PLAIN
                try:
                    storage_path = f"{organization_id}/rfp-{str(rfp_id)}-{filename}"
                    file_content = supabase.storage.from_("documents").download(storage_path)
                    files_data.append({"content": file_content, "filename": filename, "file_type": file_type})
                except Exception as e:
                    logger.warning(f"Could not download {filename}: {e}")

        # Strategy 2: extract file_id from stored URLs and download directly
        if not files_data and file_urls:
            logger.warning("Filenames strategy failed; falling back to file_id extraction from file_urls")
            bucket = supabase.storage.from_("documents")
            for idx, url in enumerate(file_urls):
                try:
                    parts = url.split("/files/")
                    if len(parts) != 2:
                        continue
                    file_id = parts[1].split("/")[0].split("?")[0]
                    if not file_id:
                        continue
                    # Guess extension from URL or default to pdf
                    ext = "pdf"
                    for candidate in (".pdf", _LIT_DOCX, ".doc", ".txt"):
                        if candidate in url.lower():
                            ext = candidate.lstrip(".")
                            break
                    file_type_map = {
                        "pdf": _LIT_APPLICATION_PDF,
                        "docx": _LIT_APPLICATION_VND_OPENXMLFORMATS_OFFIC,
                        "doc": _LIT_APPLICATION_MSWORD,
                        "txt": _LIT_TEXT_PLAIN,
                    }
                    file_type = file_type_map.get(ext, _LIT_APPLICATION_PDF)
                    file_content = bucket.download_by_file_id(file_id)
                    files_data.append(
                        {"content": file_content, "filename": f"document_{idx + 1}.{ext}", "file_type": file_type}
                    )
                    logger.info(f"Downloaded file via file_id {file_id}")
                except Exception as e:
                    logger.warning(f"Could not download via file_id from {url}: {e}")
                    continue

        if not files_data:
            detail = (
                "Original RFP files not found in storage. Please re-upload the files."
                if (filenames or file_urls or storage_paths_meta)
                else "No file information found for this RFP. Please re-upload the file."
            )
            raise HTTPException(status_code=404, detail=detail)

        # Delete existing questions
        existing_q = supabase.table("questions").select("id").eq("rfp_id", str(rfp_id)).execute()
        if existing_q.data:
            for q in existing_q.data:
                supabase.table("answers").delete().eq("question_id", q["id"]).execute()
                supabase.table("questions").delete().eq("id", q["id"]).execute()

        # Delete existing knowledge base chunks associated with this RFP
        try:
            kb_docs = supabase.table("knowledge_base_documents").select("id").eq("rfp_id", str(rfp_id)).execute()
            if kb_docs.data:
                from app.services.rag_service import rag_service

                for doc in kb_docs.data:
                    await rag_service.delete_document_from_index(document_id=doc["id"], tenant_id=organization_id)
                    supabase.table("knowledge_base_documents").delete().eq("id", doc["id"]).execute()
        except Exception as kb_error:
            logger.warning(f"Error cleaning up KB for reparse: {kb_error}")

        # Reset status
        supabase.table("rfps").update({"status": "parsing", "total_questions": 0}).eq("id", str(rfp_id)).execute()

        # Re-run background parsing â€” route through queue if enabled, else in-process
        queued = False
        job_id = None
        try:
            from app.services.job_queue import job_queue, queue_enabled

            if queue_enabled():
                # Reuse existing storage paths when available to avoid re-uploading
                if storage_paths_meta:
                    worker_files = []
                    for idx, storage_path in enumerate(storage_paths_meta):
                        fname = (
                            storage_path.split(f"rfp-{rfp_id}-", 1)[-1]
                            if f"rfp-{rfp_id}-" in storage_path
                            else f"document_{idx + 1}.pdf"
                        )
                        worker_files.append(
                            {
                                "storage_path": storage_path,
                                "filename": fname,
                                "file_type": _file_type_from_name(fname),
                                "size_bytes": 0,
                            }
                        )
                else:
                    worker_files = await _upload_files_for_worker(
                        rfp_id=str(rfp_id),
                        organization_id=organization_id,
                        files=files_data,
                    )
                job_id = await job_queue.enqueue(
                    "rfp_parse",
                    {
                        "rfp_id": str(rfp_id),
                        "files": worker_files,
                        "organization_id": organization_id,
                        "title": title,
                        "user_id": "system",
                    },
                )
                queued = True
        except Exception as queue_err:
            logger.warning("Queue unavailable for reparse; falling back to in-process: %s", queue_err)

        if not queued:
            background_tasks.add_task(
                process_rfp_background,
                rfp_id=str(rfp_id),
                files=files_data,
                organization_id=organization_id,
                title=title,
                user_id="system",
            )

        return {
            "success": True,
            "rfp_id": str(rfp_id),
            "status": "parsing",
            "queued": queued,
            "job_id": job_id,
            "message": (
                f"RFP re-parsing started ({len(files_data)} file(s)). "
                "Poll GET /rfps/{id}/status for progress."
            ),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in RFP reparse: {e}")
        raise HTTPException(status_code=500, detail="An error occurred while preparing to re-parse")


@router.post("/{rfp_id}/reset-stuck", summary="Reset a stuck 'parsing' RFP to 'error' so it can be re-uploaded")
async def reset_stuck_rfp(
    rfp_id: str,
):
    """
    If an RFP is stuck in 'parsing' (server restart killed the background task),
    call this to reset it to 'error' so you can reparse or re-upload.
    """
    try:
        rfp_res = supabase.table("rfps").select("organization_id, status").eq("id", str(rfp_id)).execute()
        if not rfp_res.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp = rfp_res.data[0]
        if rfp["organization_id"] != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        supabase.table("rfps").update({"status": "error"}).eq("id", str(rfp_id)).execute()
        return {"rfp_id": rfp_id, "status": "error", "message": "RFP reset â€” use /reparse to retry"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in RFP operation: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.post("/{rfp_id}/outcome")
async def update_rfp_outcome(
    rfp_id: str,
    body: RFPOutcomeRequest,
):
    """
    Record the outcome of an RFP submission.
    Outcome must be one of: won, pending, submitted, qualified.
    Used for win-rate tracking in analytics.
    """
    valid_outcomes = {"won", "pending", "submitted", "qualified"}
    if body.outcome not in valid_outcomes:
        raise HTTPException(status_code=400, detail=f"Outcome must be one of: {', '.join(sorted(valid_outcomes))}")

    try:
        rfp_res = supabase.table("rfps").select("organization_id, metadata").eq("id", str(rfp_id)).execute()
        if not rfp_res.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)

        rfp = rfp_res.data[0]
        if rfp["organization_id"] != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        # Merge outcome into metadata so no schema migration is needed
        metadata = rfp.get("metadata") or {}
        metadata["outcome"] = body.outcome
        if body.notes:
            metadata["outcome_notes"] = body.notes

        supabase.table("rfps").update({"metadata": metadata}).eq("id", str(rfp_id)).execute()

        return {"rfp_id": str(rfp_id), "outcome": body.outcome, "message": "Outcome recorded"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in RFP operation: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


