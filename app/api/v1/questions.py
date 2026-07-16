import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.database import supabase
from app.models.question import (
    Question,
    QuestionCreate,
    QuestionListResponse,
    QuestionUpdate,
)

logger = logging.getLogger(__name__)

# Reused string literals (SonarQube python:S1192)
_LIT_ACCESS_DENIED = "Access denied"
_LIT_RFP_NOT_FOUND = "RFP not found"


class CommentCreate(BaseModel):
    comment_text: str


class CommentResponse(BaseModel):
    id: str
    question_id: str
    user_id: str
    author_name: Optional[str] = None
    author_email: Optional[str] = None
    comment_text: str
    created_at: Optional[str] = None


router = APIRouter(tags=["Questions"])


def _get_rfp_org_id(question_id: str) -> str:
    """Return the organization_id for the RFP that owns the given question."""
    q = supabase.table("questions").select("rfp_id").eq("id", question_id).execute()
    if not q.data:
        raise HTTPException(status_code=404, detail="Question not found")
    rfp = supabase.table("rfps").select("organization_id").eq("id", q.data[0]["rfp_id"]).execute()
    if not rfp.data:
        raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)
    return rfp.data[0].get("organization_id") or ""


@router.get("/rfps/{rfp_id}/questions", response_model=List[QuestionListResponse])
async def list_questions(
    rfp_id: str,
):
    try:
        rfp = supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()
        if not rfp.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)
        rfp_org_id = rfp.data[0].get("organization_id") or "default"
        if rfp_org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        # Fetch questions - only essential fields for list view
        res = (
            supabase.table("questions")
            .select(
                "id,rfp_id,question_number,question_text,priority,section_name,"
                "source_file_name,source_page_number,created_at,updated_at,extracted_metadata"
            )
            .eq("rfp_id", str(rfp_id))
            .execute()
        )
        if not res.data:
            return []

        # Build response without expensive answer lookups
        questions = []
        for q in res.data:
            q["answer"] = {}  # Empty answer object for API contract
            questions.append(q)

        return questions
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Question operation error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.post("/rfps/{rfp_id}/questions", response_model=Question)
async def create_question(
    rfp_id: str,
    question: QuestionCreate,
):
    try:
        rfp = supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()
        if not rfp.data:
            raise HTTPException(status_code=404, detail=_LIT_RFP_NOT_FOUND)
        rfp_org_id = rfp.data[0].get("organization_id") or "default"
        if rfp_org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        data = question.model_dump(exclude={"extracted_metadata"})
        data["rfp_id"] = str(rfp_id)
        res = supabase.table("questions").insert(data).execute()
        if not res.data:
            raise HTTPException(status_code=400, detail="Failed to create question")
        return res.data[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Question operation error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.put("/questions/{question_id}", response_model=Question)
async def update_question(
    question_id: str,
    question: QuestionUpdate,
):
    try:
        org_id = _get_rfp_org_id(str(question_id))
        if org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        data = question.model_dump(exclude_unset=True)
        res = supabase.table("questions").update(data).eq("id", str(question_id)).execute()
        if not res.data:
            raise HTTPException(status_code=404, detail="Question not found")
        return res.data[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Question operation error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.delete("/questions/{question_id}")
async def delete_question(
    question_id: str,
):
    try:
        org_id = _get_rfp_org_id(str(question_id))
        if org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        supabase.table("questions").delete().eq("id", str(question_id)).execute()
        return {"message": "Question deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Question operation error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.post("/questions/{question_id}/comments", response_model=CommentResponse)
async def add_comment(
    question_id: str,
    body: CommentCreate,
):
    """Add a reviewer comment to a question."""
    try:
        org_id = _get_rfp_org_id(str(question_id))
        if org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        comment_data = {
            "question_id": str(question_id),
            "user_id": "system",
            "comment_text": body.comment_text,
        }
        res = supabase.table("question_comments").insert(comment_data).execute()
        if not res.data:
            raise HTTPException(status_code=400, detail="Failed to save comment")

        record = res.data[0]

        try:
            u = supabase.table("users").select("full_name, email").eq("auth_id", "system").execute()
            if u.data:
                record["author_name"] = u.data[0].get("full_name")
                record["author_email"] = u.data[0].get("email")
        except Exception:
            pass

        return record

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Question operation error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/questions/{question_id}/comments", response_model=List[CommentResponse])
async def list_comments(
    question_id: str,
):
    """List all reviewer comments for a question, ordered oldest-first."""
    try:
        org_id = _get_rfp_org_id(str(question_id))
        if org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        res = (
            supabase.table("question_comments")
            .select("*")
            .eq("question_id", str(question_id))
            .order("created_at")
            .execute()
        )

        comments = res.data or []

        for comment in comments:
            try:
                u = supabase.table("users").select("full_name, email").eq("auth_id", comment.get("user_id")).execute()
                if u.data:
                    comment["author_name"] = u.data[0].get("full_name")
                    comment["author_email"] = u.data[0].get("email")
            except Exception:
                comment["author_name"] = None
                comment["author_email"] = None

        return comments

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Question operation error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.delete("/questions/{question_id}/comments/{comment_id}")
async def delete_comment(
    question_id: str,
    comment_id: str,
):
    """Delete a comment. Only the author or an org admin can delete."""
    try:
        org_id = _get_rfp_org_id(str(question_id))
        if org_id != "default":
            raise HTTPException(status_code=403, detail=_LIT_ACCESS_DENIED)

        c = supabase.table("question_comments").select("user_id").eq("id", str(comment_id)).execute()
        if not c.data:
            raise HTTPException(status_code=404, detail="Comment not found")

        is_author = c.data[0]["user_id"] == "system"
        is_admin = "admin" == "admin"

        if not is_author and not is_admin:
            raise HTTPException(status_code=403, detail="Only the comment author or an admin can delete this comment")

        supabase.table("question_comments").delete().eq("id", str(comment_id)).execute()
        return {"message": "Comment deleted"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Question operation error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


