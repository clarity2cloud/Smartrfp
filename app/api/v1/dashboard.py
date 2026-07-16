import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException

from app.core.database import supabase

logger = logging.getLogger(__name__)

# Reused string literals (SonarQube python:S1192)
_LIT_ACCESS_DENIED = "Access denied"
_LIT_ACCESS_DENIED_TO_THIS_ORGANIZATION = "Access denied to this organization"

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


def _chunked(items: list, size: int) -> list:
    """Yield fixed-size chunks to keep Appwrite IN queries within limits."""
    return [items[i : i + size] for i in range(0, len(items), size)]


def _get_rfps(tenant_id: str, organization_id: Optional[str]):
    """Return all RFP records visible to the tenant."""
    query = supabase.table("rfps").select("*").eq("organization_id", tenant_id)
    res = query.execute()
    return res.data or []


def _get_questions_for_rfps(rfp_ids: list) -> list:
    if not rfp_ids:
        return []
    rows: list = []
    for rfp_id_chunk in _chunked(rfp_ids, 100):
        res = supabase.table("questions").select("*").in_("rfp_id", rfp_id_chunk).execute()
        rows.extend(res.data or [])
    return rows


def _get_answers_for_questions(question_ids: list) -> list:
    if not question_ids:
        return []
    rows: list = []
    for question_id_chunk in _chunked(question_ids, 100):
        res = supabase.table("answers").select("*").in_("question_id", question_id_chunk).execute()
        rows.extend(res.data or [])
    return rows


@router.get("/overview")
async def get_dashboard_overview(
    organization_id: Optional[str] = None,
):
    """Get dashboard overview with key metrics."""
    try:
        tenant_id = "default"

        rfps_data = _get_rfps(tenant_id, organization_id)
        total_rfps = len(rfps_data)

        if total_rfps == 0:
            return {
                "total_rfps": 0,
                "active_rfps": 0,
                "completed_rfps": 0,
                "total_questions": 0,
                "total_answers": 0,
                "kb_documents": 0,
                "average_completion_rate": 0,
                "answer_rate": 0,
            }

        active_rfps = sum(1 for r in rfps_data if r.get("status") == "in_progress")
        completed_rfps = sum(1 for r in rfps_data if r.get("status") == "completed")

        rfp_ids = [r["id"] for r in rfps_data]
        questions = _get_questions_for_rfps(rfp_ids)
        total_questions = len(questions)

        question_ids = [q["id"] for q in questions]
        answers = _get_answers_for_questions(question_ids)
        total_answers = len(answers)

        kb_res = supabase.table("knowledge_base_documents").select("*").eq("organization_id", tenant_id).execute()
        kb_documents = len(kb_res.data) if kb_res.data else 0

        progress_sum = sum(r.get("progress", 0) for r in rfps_data)
        avg_completion = progress_sum / total_rfps if total_rfps > 0 else 0

        return {
            "total_rfps": total_rfps,
            "active_rfps": active_rfps,
            "completed_rfps": completed_rfps,
            "total_questions": total_questions,
            "total_answers": total_answers,
            "kb_documents": kb_documents,
            "average_completion_rate": round(avg_completion, 2),
            "answer_rate": round((total_answers / total_questions * 100) if total_questions > 0 else 0, 2),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Dashboard error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/recent-rfps")
async def get_recent_rfps(
    limit: int = 10,
    organization_id: Optional[str] = None,
):
    """Get recently created or updated RFPs."""
    try:
        tenant_id = "default"

        response = (
            supabase.table("rfps")
            .select("*")
            .eq("organization_id", tenant_id)
            .order("updated_at", desc=True)
            .limit(limit)
            .execute()
        )
        rfps = response.data or []

        enhanced_rfps = []
        for rfp in rfps:
            questions_res = supabase.table("questions").select("*").eq("rfp_id", rfp["id"]).execute()
            q_count = len(questions_res.data) if questions_res.data else 0

            answer_count = 0
            if questions_res.data:
                q_ids = [q["id"] for q in questions_res.data]
                answers_res = supabase.table("answers").select("*").in_("question_id", q_ids).execute()
                answer_count = len(answers_res.data) if answers_res.data else 0

            enhanced_rfps.append(
                {
                    **rfp,
                    "total_questions": q_count,
                    "answered_questions": answer_count,
                }
            )

        return enhanced_rfps

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Dashboard error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/activity-log")
async def get_activity_log(
    limit: int = 50,
    organization_id: Optional[str] = None,
):
    """Get recent activity log."""
    try:
        tenant_id = "default"
        activities = []

        rfps = (
            supabase.table("rfps")
            .select("id, title, created_at")
            .eq("organization_id", tenant_id)
            .order("created_at", desc=True)
            .limit(10)
            .execute()
        )

        for rfp in rfps.data or []:
            activities.append(
                {
                    "type": "rfp_created",
                    "description": f"RFP created: {rfp.get('title', 'Untitled')}",
                    "timestamp": rfp.get("created_at"),
                    "rfp_id": rfp.get("id"),
                }
            )

        rfp_data = _get_rfps(tenant_id, organization_id)
        rfp_ids = [r["id"] for r in rfp_data]
        if rfp_ids:
            q_res = supabase.table("questions").select("id").in_("rfp_id", rfp_ids).execute()
            q_ids = [q["id"] for q in (q_res.data or [])]
            if q_ids:
                ans_res = (
                    supabase.table("answers")
                    .select("id, created_at, question_id")
                    .in_("question_id", q_ids)
                    .order("created_at", desc=True)
                    .limit(10)
                    .execute()
                )
                for answer in ans_res.data or []:
                    activities.append(
                        {
                            "type": "answer_generated",
                            "description": "Answer generated for question",
                            "timestamp": answer.get("created_at"),
                            "answer_id": answer.get("id"),
                        }
                    )

        activities.sort(key=lambda x: x.get("timestamp") or "", reverse=True)
        return activities[:limit]

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Dashboard error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/rfps/{rfp_id}/progress")
async def get_rfp_progress(
    rfp_id: str,
):
    """Get detailed progress for a specific RFP."""
    try:
        rfp_response = supabase.table("rfps").select("*").eq("id", str(rfp_id)).execute()
        if not rfp_response.data:
            raise HTTPException(status_code=404, detail="RFP not found")

        rfp = rfp_response.data[0]

        questions = supabase.table("questions").select("*").eq("rfp_id", str(rfp_id)).execute()
        questions_data = questions.data or []
        total_questions = len(questions_data)

        q_ids = [q["id"] for q in questions_data]
        answers_data = _get_answers_for_questions(q_ids)

        status_counts = {
            "ai_draft": 0,
            "needs_review": 0,
            "approved": 0,
            "pending": total_questions - len(answers_data),
        }
        for answer in answers_data:
            status = answer.get("status", "ai_draft")
            if status in status_counts:
                status_counts[status] += 1

        progress = (len(answers_data) / total_questions * 100) if total_questions > 0 else 0

        return {
            "rfp_id": str(rfp_id),
            "rfp_title": rfp.get("title"),
            "total_questions": total_questions,
            "answered": len(answers_data),
            "pending": status_counts["pending"],
            "progress_percentage": round(progress, 2),
            "by_status": status_counts,
            "estimated_completion": None,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Dashboard error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/statistics")
async def get_statistics(
    organization_id: Optional[str] = None,
    days: int = 30,
):
    """Get statistics for the specified time period."""
    try:
        tenant_id = "default"

        cutoff_date = datetime.now() - timedelta(days=days)
        cutoff_str = cutoff_date.isoformat()

        rfps_data = (
            supabase.table("rfps")
            .select("*")
            .eq("organization_id", tenant_id)
            .gte("created_at", cutoff_str)
            .execute()
            .data
            or []
        )
        rfps_created = len(rfps_data)

        rfp_ids = [r["id"] for r in _get_rfps(tenant_id, organization_id)]
        questions_data = _get_questions_for_rfps(rfp_ids)
        q_ids = [q["id"] for q in questions_data]

        answers_data: list = []
        for question_id_chunk in _chunked(q_ids, 100):
            ans_res = (
                supabase.table("answers")
                .select("*")
                .in_("question_id", question_id_chunk)
                .gte("created_at", cutoff_str)
                .execute()
            )
            answers_data.extend(ans_res.data or [])

        answers_generated = len(answers_data)
        avg_confidence = 0.0
        if answers_data:
            avg_confidence = sum(a.get("confidence_score", 0) for a in answers_data) / len(answers_data)

        return {
            "period_days": days,
            "rfps_created": rfps_created,
            "answers_generated": answers_generated,
            "average_confidence_score": round(avg_confidence, 3),
            "answers_per_rfp": round(answers_generated / rfps_created if rfps_created > 0 else 0, 2),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Dashboard error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")


@router.get("/analytics")
async def get_analytics(
    organization_id: Optional[str] = None,
):
    """Advanced analytics: top KB docs, unanswered categories, answer reuse rate."""
    try:
        tenant_id = "default"

        # --- 1. Top KB Documents ---
        top_kb_docs = []
        try:
            kb_res = (
                supabase.table("knowledge_base_documents")
                .select("id, title, file_url, metadata")
                .eq("organization_id", tenant_id)
                .execute()
            )
            kb_docs = kb_res.data or []

            rfp_ids = [r["id"] for r in _get_rfps(tenant_id, organization_id)]
            q_ids = [q["id"] for q in _get_questions_for_rfps(rfp_ids)]
            all_answers = _get_answers_for_questions(q_ids)

            doc_hit_count: dict = {}
            for answer in all_answers:
                sources = answer.get("sources") or []
                if isinstance(sources, list):
                    for src in sources:
                        doc_id = src.get("document_id") if isinstance(src, dict) else None
                        if doc_id:
                            doc_hit_count[doc_id] = doc_hit_count.get(doc_id, 0) + 1

            for doc in kb_docs:
                doc_id = doc.get("id", "")
                top_kb_docs.append(
                    {
                        "document_id": doc_id,
                        "title": doc.get("title", "Unknown"),
                        "times_used": doc_hit_count.get(doc_id, 0),
                    }
                )

            top_kb_docs.sort(key=lambda x: x["times_used"], reverse=True)
            top_kb_docs = top_kb_docs[:10]
        except Exception:
            top_kb_docs = []

        # --- 2. Unanswered Question Tracking (Categories Removed) ---
        unanswered_categories: dict = {}

        # --- 3. Answer Reuse Rate ---
        answer_reuse_rate = 0.0
        total_answers_count = 0
        reused_answers_count = 0
        try:
            rfp_ids = [r["id"] for r in _get_rfps(tenant_id, organization_id)]
            q_ids_all = [q["id"] for q in _get_questions_for_rfps(rfp_ids)]
            all_answers_list = _get_answers_for_questions(q_ids_all)
            total_answers_count = len(all_answers_list)

            text_seen: dict = {}
            for ans in all_answers_list:
                key = (ans.get("answer_text") or "")[:200].strip().lower()
                if key:
                    text_seen[key] = text_seen.get(key, 0) + 1
            reused_answers_count = sum(v - 1 for v in text_seen.values() if v > 1)
            if total_answers_count > 0:
                answer_reuse_rate = round(reused_answers_count / total_answers_count * 100, 2)
        except Exception:
            pass

        # --- 4. Pipeline Stage Tracking ---
        win_rate_data = {
            "pending": 0,
            "submitted": 0,
            "qualified": 0,
            "won": 0,
            "total_active": 0,
            "win_rate_percent": 0.0,
        }
        try:
            all_rfps = _get_rfps(tenant_id, organization_id)
            for rfp in all_rfps:
                outcome = (rfp.get("metadata") or {}).get("outcome")
                if outcome == "won":
                    win_rate_data["won"] += 1
                elif outcome == "pending":
                    win_rate_data["pending"] += 1
                elif outcome == "submitted":
                    win_rate_data["submitted"] += 1
                elif outcome == "qualified":
                    win_rate_data["qualified"] += 1

            active_total = (
                win_rate_data["pending"]
                + win_rate_data["submitted"]
                + win_rate_data["qualified"]
                + win_rate_data["won"]
            )
            win_rate_data["total_active"] = active_total
            if active_total > 0:
                win_rate_data["win_rate_percent"] = round(win_rate_data["won"] / active_total * 100, 2)
        except Exception:
            pass

        # --- 5. Time-Saved Auto-Calculation ---
        MINUTES_SAVED_PER_ANSWER = 30
        time_saved_data: Dict[str, Any] = {"ai_answers_count": 0, "minutes_saved": 0, "hours_saved": 0.0}
        try:
            rfp_ids_ts = [r["id"] for r in _get_rfps(tenant_id, organization_id)]
            q_ids_ts = [q["id"] for q in _get_questions_for_rfps(rfp_ids_ts)]
            all_answers_ts = _get_answers_for_questions(q_ids_ts)
            ai_count = sum(
                1
                for a in all_answers_ts
                if a.get("model") or a.get("generated_by") == "ai" or a.get("confidence_score") is not None
            )
            minutes_saved = ai_count * MINUTES_SAVED_PER_ANSWER
            time_saved_data = {
                "ai_answers_count": ai_count,
                "minutes_saved": minutes_saved,
                "hours_saved": round(minutes_saved / 60, 1),
                "assumption": f"{MINUTES_SAVED_PER_ANSWER} min saved per AI-generated answer",
            }
        except Exception:
            pass

        return {
            "top_kb_documents": top_kb_docs,
            "unanswered_by_category": unanswered_categories,
            "answer_reuse": {
                "total_answers": total_answers_count,
                "reused_answers": reused_answers_count,
                "reuse_rate_percent": answer_reuse_rate,
            },
            "win_rate": win_rate_data,
            "time_saved": time_saved_data,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Dashboard error: {e}")
        raise HTTPException(status_code=400, detail="An error occurred")
