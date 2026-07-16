import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.core.database import supabase
from app.models.answer import Answer, AnswerUpdate
from app.services import audit_service, webhook_service

logger = logging.getLogger(__name__)

# Reused string literals (SonarQube python:S1192)
_LIT_ACCESS_DENIED = "Access denied"
_LIT_QUESTION_NOT_FOUND = "Question not found"


router = APIRouter(tags=["Answers"])

VALID_TONES = {"concise", "standard", "detailed"}


def _assert_questions_owned(questions: List[Dict[str, Any]], tenant_id: str) -> None:
    """
    Ensure every question belongs to an RFP owned by `tenant_id`.

    Without this, a caller could pass question_ids belonging to another
    organization and have answers generated against them (cross-tenant IDOR).
    If ANY question is not owned, the whole batch is denied — we don't silently
    drop the foreign IDs, as that would leak which IDs exist.
    """
    rfp_ids = {str(q.get("rfp_id")) for q in questions if q.get("rfp_id")}
    owned: set = set()
    if rfp_ids:
        rfps_res = supabase.table("rfps").select("id,organization_id").in_("id", list(rfp_ids)).execute()
        for r in rfps_res.data or []:
            if str(r.get("organization_id")) == str(tenant_id):
                owned.add(str(r.get("id")))
    if any(str(q.get("rfp_id")) not in owned for q in questions):
        raise HTTPException(
            status_code=403,
            detail="Access denied to one or more questions",
        )


class RegenerateRequest(BaseModel):
    previous_answer: Optional[str] = None
    user_feedback: Optional[str] = None
    tone: str = "standard"


class BatchGenerateRequest(BaseModel):
    question_ids: List[str]
    tone: str = "standard"


class AnswerListItem(BaseModel):
    id: str
    question_id: str
    question_number: Optional[str] = None
    question_text: Optional[str] = None
    section_name: Optional[str] = None
    answer_text: Optional[str] = None
    status: Optional[str] = None
    confidence_score: Optional[float] = 0.0
    tone: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class AnswerListResponse(BaseModel):
    success: bool = True
    items: List[AnswerListItem]
    limit: int
    offset: int
    total: int


def _get_answer_org_id(answer_id: str) -> str:
    """Return the organization_id for the RFP that owns the given answer (3-step lookup)."""
    a = supabase.table("answers").select("question_id,rfp_id").eq("id", answer_id).execute()
    if not a.data:
        raise HTTPException(status_code=404, detail="Answer not found")
    answer_row = a.data[0]
    rfp_id = answer_row.get("rfp_id")
    if not rfp_id:
        q = supabase.table("questions").select("rfp_id").eq("id", answer_row["question_id"]).execute()
        if not q.data:
            raise HTTPException(status_code=404, detail=_LIT_QUESTION_NOT_FOUND)
        rfp_id = q.data[0]["rfp_id"]
    r = supabase.table("rfps").select("organization_id").eq("id", rfp_id).execute()
    if not r.data:
        raise HTTPException(status_code=404, detail="RFP not found")
    return r.data[0]["organization_id"]


@router.get("/rfps/{rfp_id}/answers", response_model=AnswerListResponse)
async def list_answers_for_rfp(
    rfp_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status: Optional[str] = Query(default=None, description="Filter by answer status"),
):
    """
    List answers for a single RFP, with question context for the Answers page.
    """
    try:
        rfp_res = supabase.table("rfps").select("id,organization_id").eq("id", str(rfp_id)).execute()
        if not rfp_res.data:
            raise HTTPException(status_code=404, detail="RFP not found")

        q_res = (
            supabase.table("questions")
            .select("id,question_number,question_text,section_name")
            .eq("rfp_id", str(rfp_id))
            .execute()
        )
        questions = q_res.data or []
        if not questions:
            return AnswerListResponse(items=[], limit=limit, offset=offset, total=0)

        q_by_id = {q["id"]: q for q in questions if q.get("id")}

        a_query = (
            supabase.table("answers")
            .select("id,question_id,answer_text,status,confidence_score,tone,created_at,updated_at")
            .eq("rfp_id", str(rfp_id))
            .order("updated_at", desc=True)
            .offset(offset)
            .limit(limit)
        )
        if status:
            a_query = a_query.eq("status", status)

        a_res = a_query.execute()
        rows = a_res.data or []

        items = []
        for row in rows:
            q = q_by_id.get(row.get("question_id"), {})
            items.append(
                AnswerListItem(
                    id=row.get("id") or "",
                    question_id=row.get("question_id") or "",
                    question_number=q.get("question_number"),
                    question_text=q.get("question_text"),
                    section_name=q.get("section_name"),
                    answer_text=row.get("answer_text"),
                    status=row.get("status"),
                    confidence_score=row.get("confidence_score") or 0.0,
                    tone=row.get("tone"),
                    created_at=row.get("created_at"),
                    updated_at=row.get("updated_at"),
                )
            )

        total_query = supabase.table("answers").select("id", count="exact").eq("rfp_id", str(rfp_id))
        if status:
            total_query = total_query.eq("status", status)
        total_res = total_query.execute()
        total = total_res.count if hasattr(total_res, "count") and total_res.count is not None else len(items)

        return AnswerListResponse(items=items, limit=limit, offset=offset, total=int(total))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing answers: {e}")
        raise HTTPException(status_code=400, detail="An error occurred while fetching answers")


@router.post("/questions/{question_id}/generate-answer")
async def generate_answer(
    question_id: str,
    tone: str = "standard",
    compliance_requirements: Optional[str] = None,
):
    """
    Generate AI answer for a question using RAG + LLM.

    - **tone**: `concise` | `standard` | `detailed`
    - **compliance_requirements**: Optional comma-separated compliance requirements
    """
    try:
        if tone not in VALID_TONES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid tone. Must be one of: {', '.join(VALID_TONES)}",
            )

        from app.services.answer_generator import answer_generator_service

        question_response = supabase.table("questions").select("*").eq("id", str(question_id)).execute()
        if not question_response.data:
            raise HTTPException(status_code=404, detail=_LIT_QUESTION_NOT_FOUND)

        question = question_response.data[0]
        effective_org_id = "default"

        compliance_list = (
            [r.strip() for r in compliance_requirements.split(",") if r.strip()] if compliance_requirements else None
        )

        result = await answer_generator_service.generate_answer_for_question(
            question_id=str(question_id),
            question_text=question["question_text"],
            organization_id=effective_org_id,
            tone=tone,
            compliance_requirements=compliance_list,
            auth_token=None,
        )

        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error"))

        # Credits handling removed for single-tenant mode

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing answers: {e}")
        raise HTTPException(status_code=400, detail="An error occurred while fetching answers")


@router.post("/questions/{question_id}/regenerate-answer")
async def regenerate_answer(
    question_id: str,
    body: RegenerateRequest,
):
    """
    Regenerate an answer with optional user feedback and previous answer context.

    - **previous_answer**: The answer to improve
    - **user_feedback**: Instructions on what to change
    - **tone**: `concise` | `standard` | `detailed`
    """
    try:
        if body.tone not in VALID_TONES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid tone. Must be one of: {', '.join(VALID_TONES)}",
            )

        effective_org_id = "default"

        question_response = supabase.table("questions").select("*").eq("id", str(question_id)).execute()
        if not question_response.data:
            raise HTTPException(status_code=404, detail=_LIT_QUESTION_NOT_FOUND)

        question = question_response.data[0]

        from app.services.answer_generator import answer_generator_service

        result = await answer_generator_service.regenerate_answer(
            question_id=str(question_id),
            question_text=question["question_text"],
            organization_id=effective_org_id,
            previous_answer=body.previous_answer,
            user_feedback=body.user_feedback,
            tone=body.tone,
        )

        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error"))

        # Credits handling removed for single-tenant mode

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing answers: {e}")
        raise HTTPException(status_code=400, detail="An error occurred while fetching answers")


@router.post("/answers/batch-generate")
async def batch_generate_answers(
    body: BatchGenerateRequest,
    request: Request,
):
    """
    Generate answers for multiple questions in one request.

    - **question_ids**: List of question IDs
    - **organization_id**: Organization ID
    - **tone**: `concise` | `standard` | `detailed`
    """
    try:
        if body.tone not in VALID_TONES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid tone. Must be one of: {', '.join(VALID_TONES)}",
            )

        effective_org_id = "default"

        if not body.question_ids:
            raise HTTPException(status_code=400, detail="question_ids must not be empty")

        questions_res = supabase.table("questions").select("*").in_("id", body.question_ids).execute()

        questions = questions_res.data or []
        if not questions:
            raise HTTPException(status_code=404, detail="No questions found for given IDs")

        rfp_ids = sorted({str(q.get("rfp_id")) for q in questions if q.get("rfp_id")})

        try:
            from app.services.job_queue import job_queue, queue_enabled

            if queue_enabled():
                job_id = await job_queue.enqueue(
                    "answer_batch",
                    {
                        "question_ids": body.question_ids,
                        "organization_id": effective_org_id,
                        "tone": body.tone,
                        "user_id": None,
                        "auth_token": None,
                    },
                )
                try:
                    supabase.table("questions").update({"status": "in_progress"}).in_("id", body.question_ids).execute()
                except Exception as status_err:
                    logger.warning("Could not mark queued answer questions in_progress: %s", status_err)
                # Audit logging removed for single-tenant mode
                return {
                    "success": True,
                    "queued": True,
                    "job_id": job_id,
                    "total_questions": len(questions),
                    "status": "queued",
                    "message": "Answer generation queued. Poll questions/answers to see results as they are saved.",
                }
        except HTTPException:
            raise
        except Exception as queue_err:
            logger.warning("Answer queue unavailable; falling back to in-request generation: %s", queue_err)

        from app.services.answer_generator import answer_generator_service

        result = await answer_generator_service.generate_answers_batch(
            questions=questions,
            organization_id=effective_org_id,
            tone=body.tone,
            auth_token=None,
        )

        # Audit logging removed for single-tenant mode
        successful = len(result.get("results", []))
        await webhook_service.deliver(
            effective_org_id,
            webhook_service.EVENT_BATCH_COMPLETED,
            {
                "total_questions": len(body.question_ids),
                "successful_answers": successful,
                "rfp_ids": rfp_ids,
                "tone": body.tone,
            },
        )

        # Credits handling removed for single-tenant mode

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing answers: {e}")
        raise HTTPException(status_code=400, detail="An error occurred while fetching answers")


@router.put("/answers/{answer_id}", response_model=Answer)
async def update_answer(
    answer_id: str,
    answer: AnswerUpdate,
):
    """
    Update an answer, including status changes (ai_drafted, needs_review, approved).
    """
    try:

        data = answer.model_dump(exclude_unset=True, mode="json")

        if "status" in data:
            valid_statuses = ["ai_drafted", "needs_review", "approved", "ai_draft"]
            if data["status"] not in valid_statuses:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid status. Must be one of: {', '.join(valid_statuses)}",
                )

        res = supabase.table("answers").update(data).eq("id", str(answer_id)).execute()

        if not res.data:
            raise HTTPException(status_code=404, detail="Answer not found or update failed")

        return res.data[0]

    except HTTPException:
        raise
    except Exception as e:
        import logging

        logging.error(f"Error updating answer {answer_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/answers/{answer_id}", response_model=Answer)
async def get_answer(
    answer_id: str,
):
    """Get a specific answer by ID."""
    try:

        res = supabase.table("answers").select("*").eq("id", str(answer_id)).execute()

        if not res.data:
            raise HTTPException(status_code=404, detail="Answer not found")

        return res.data[0]

    except HTTPException:
        raise
    except Exception as e:
        import logging

        logging.error(f"Error getting answer {answer_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


class ManualAnswerRequest(BaseModel):
    answer_text: str = Field(..., min_length=1, max_length=50000)
    tone: str = "standard"


@router.post("/questions/{question_id}/answers", response_model=Answer)
async def create_manual_answer(
    question_id: str,
    body: ManualAnswerRequest,
):
    """
    Save a user-written answer for a question.
    Use this when the user wants to write their own answer instead of or
    in addition to an AI-generated one.
    """
    try:
        q = supabase.table("questions").select("rfp_id").eq("id", str(question_id)).execute()
        if not q.data:
            raise HTTPException(status_code=404, detail=_LIT_QUESTION_NOT_FOUND)
        rfp_id = q.data[0]["rfp_id"]

        # If an answer already exists, update it instead of inserting a duplicate
        existing = supabase.table("answers").select("id").eq("question_id", str(question_id)).execute()
        if existing.data:
            answer_id = existing.data[0]["id"]
            res = (
                supabase.table("answers")
                .update(
                    {
                        "answer_text": body.answer_text,
                        "status": "user_written",
                        "tone": body.tone,
                        "confidence_score": 1.0,
                        "rfp_id": rfp_id,
                    }
                )
                .eq("id", answer_id)
                .execute()
            )
        else:
            res = (
                supabase.table("answers")
                .insert(
                    {
                        "question_id": str(question_id),
                        "rfp_id": rfp_id,
                        "answer_text": body.answer_text,
                        "status": "user_written",
                        "tone": body.tone,
                        "confidence_score": 1.0,
                        "sources": [],
                    }
                )
                .execute()
            )

        if not res.data:
            raise HTTPException(status_code=400, detail="Failed to save answer")

        # Mark the question as answered
        supabase.table("questions").update({"status": "answered"}).eq("id", str(question_id)).execute()

        return res.data[0]

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating manual answer for question {question_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/answers/{answer_id}")
async def delete_answer(
    answer_id: str,
    request: Request,
):
    """
    Delete an answer. The question's status is reset to 'new' so it can be
    regenerated or answered again.
    """
    try:
        # Get question_id before deleting so we can reset question status
        a = supabase.table("answers").select("question_id").eq("id", str(answer_id)).execute()
        question_id = a.data[0]["question_id"] if a.data else None

        supabase.table("answers").delete().eq("id", str(answer_id)).execute()

        if question_id:
            supabase.table("questions").update({"status": "new"}).eq("id", question_id).execute()

        # Audit logging removed for single-tenant mode

        return {"message": "Answer deleted", "answer_id": answer_id}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting answer {answer_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


class ComplianceCheckRequest(BaseModel):
    answer_text: str
    requirements: List[str]


@router.post("/answers/{answer_id}/check-compliance")
async def check_answer_compliance(
    answer_id: str,
    body: ComplianceCheckRequest,
):
    """
    Check if an answer meets specified compliance requirements.

    - **answer_text**: The answer text to evaluate
    - **requirements**: List of compliance requirements to check against
    """
    try:

        from app.services.ai_service import ai_service

        result = await ai_service.check_compliance(
            answer=body.answer_text,
            requirements=body.requirements,
        )

        return {"answer_id": str(answer_id), **result}

    except HTTPException:
        raise
    except Exception as e:
        import logging

        logging.error(f"Compliance check error for answer {answer_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")
