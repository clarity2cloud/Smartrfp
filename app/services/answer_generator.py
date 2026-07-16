"""
SmartRFP answer generation service.

Drop this file in:
    app/services/answer_generator.py

What this version improves:
    - True bounded parallel answer generation.
    - Concurrent RAG/context retrieval.
    - Blocking Appwrite/Supabase-style calls moved off the event loop.
    - Saves each answer as soon as it is generated, so UI polling can show progress.
    - Avoids all-or-nothing chunk retries.
    - Keeps compatibility with the existing routes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.core import cache, prompt_guard, semantic_cache
from app.core.database import supabase
from app.services.ai_service import ai_service
from app.services.embedding_service import embedding_service
from app.services.rag_service import rag_service

logger = logging.getLogger(__name__)


ANSWER_PARALLELISM = max(1, int(getattr(settings, "AI_ANSWER_PARALLELISM", 5)))
CONTEXT_PARALLELISM = max(1, int(getattr(settings, "AI_CONTEXT_PARALLELISM", 8)))
ANSWER_CONTEXT_CHARS = max(3000, int(getattr(settings, "AI_ANSWER_CONTEXT_CHARS", 9000)))
RAG_TIMEOUT_SECONDS = max(10, int(getattr(settings, "AI_RAG_TIMEOUT_SECONDS", 45)))
ANSWER_TIMEOUT_SECONDS = max(30, int(getattr(settings, "AI_ANSWER_TIMEOUT_SECONDS", 180)))


async def _to_thread(func, *args, **kwargs):
    """Run sync DB/client calls without blocking the FastAPI event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


async def _retry_db_write(label: str, func, attempts: int = 3):
    """Run an Appwrite write with retries for transient network failures."""
    last_exc: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            return await _to_thread(func)
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "%s failed attempt=%d/%d error_type=%s error=%r",
                label,
                attempt,
                attempts,
                type(exc).__name__,
                exc,
            )
            if attempt < attempts:
                await asyncio.sleep(1.5 * attempt)
    assert last_exc is not None  # attempts >= 1, so the loop always runs
    raise last_exc


def _clean_text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    return text or default


def _limit_context(context: str, limit: int = ANSWER_CONTEXT_CHARS) -> str:
    context = _clean_text(context)
    if len(context) <= limit:
        return context
    head = context[: int(limit * 0.75)]
    tail = context[-int(limit * 0.20) :]
    return f"{head}\n\n[Context shortened for generation speed.]\n\n{tail}"


class AnswerGeneratorService:
    """Service for generating RFP answers using RAG + AI."""

    def __init__(self):
        self.ai_service = ai_service
        self.rag_service = rag_service
        self._context_sem = asyncio.Semaphore(CONTEXT_PARALLELISM)
        self._answer_sem = asyncio.Semaphore(ANSWER_PARALLELISM)

    # ------------------------------------------------------------------
    # Public single-question generation
    # ------------------------------------------------------------------

    async def generate_answer_for_question(
        self,
        question_id: str,
        question_text: str,
        organization_id: str,
        tone: str = "standard",
        compliance_requirements: Optional[List[str]] = None,
        auth_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        try:
            question_stub = {
                "id": question_id,
                "question_text": question_text,
                "compliance_requirements": compliance_requirements,
            }
            result = await self._generate_one(
                question=question_stub,
                organization_id=organization_id,
                tone=tone,
                save_to_db=True,
                auth_token=auth_token,
            )
            result["latency_ms"] = round((time.monotonic() - started) * 1000)
            return result
        except Exception as exc:
            logger.exception("Answer generation failed question_id=%s", question_id)
            return {
                "success": False,
                "question_id": question_id,
                "error": f"Answer generation failed: {exc}",
                "answer": None,
                "needs_review": True,
            }

    # ------------------------------------------------------------------
    # Public batch generation
    # ------------------------------------------------------------------

    async def generate_answers_batch(
        self,
        questions: List[Dict[str, Any]],
        organization_id: str,
        tone: str = "standard",
        auth_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Generate answers for multiple questions using a bounded worker pool.

        This is faster than naive gather because it:
        - controls LLM/RAG concurrency,
        - avoids blocking the event loop with DB calls,
        - returns stable success/error accounting,
        - saves answers as soon as each item finishes.
        """
        started = time.monotonic()
        if not questions:
            return {
                "total_questions": 0,
                "successful": 0,
                "failed": 0,
                "success_rate": 0,
                "results": [],
                "errors": [],
                "latency_ms": 0,
            }

        normalized = self._normalize_question_list(questions)
        queue: asyncio.Queue[Tuple[int, Dict[str, Any]]] = asyncio.Queue()
        for index, question in enumerate(normalized):
            queue.put_nowait((index, question))

        successful: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []
        lock = asyncio.Lock()

        async def worker(worker_id: int) -> None:
            while True:
                try:
                    index, question = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return

                try:
                    result = await self._generate_one(
                        question=question,
                        organization_id=organization_id,
                        tone=tone,
                        save_to_db=True,
                        auth_token=auth_token,
                    )
                    result["order_index"] = index
                    async with lock:
                        if result.get("success"):
                            successful.append(result)
                        else:
                            failed.append(result)
                except Exception as exc:
                    logger.exception("Batch worker failed worker=%s question=%s", worker_id, question.get("id"))
                    async with lock:
                        failed.append(
                            {
                                "success": False,
                                "question_id": question.get("id"),
                                "error": str(exc),
                                "order_index": index,
                            }
                        )
                finally:
                    queue.task_done()

        worker_count = min(ANSWER_PARALLELISM, len(normalized))
        workers = [asyncio.create_task(worker(i + 1)) for i in range(worker_count)]
        await queue.join()
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

        successful.sort(key=lambda item: item.get("order_index", 0))
        failed.sort(key=lambda item: item.get("order_index", 0))

        total = len(normalized)
        latency_ms = round((time.monotonic() - started) * 1000)
        return {
            "success": len(failed) == 0,
            "total_questions": total,
            "successful": len(successful),
            "failed": len(failed),
            "success_rate": round((len(successful) / total) * 100, 2) if total else 0,
            "parallelism": worker_count,
            "latency_ms": latency_ms,
            "results": successful,
            "errors": failed,
        }

    async def generate_answers_for_rfp(
        self,
        rfp_id: str,
        organization_id: str,
        tone: str = "standard",
        auto_approve_high_confidence: bool = False,
    ) -> Dict[str, Any]:
        try:
            questions_response = await _to_thread(
                lambda: supabase.table("questions").select("*").eq("rfp_id", rfp_id).execute()
            )
            questions = questions_response.data if questions_response.data else []

            if not questions:
                return {
                    "success": False,
                    "error": "No questions found for this RFP",
                    "rfp_id": rfp_id,
                }

            batch_result = await self.generate_answers_batch(
                questions=questions,
                organization_id=organization_id,
                tone=tone,
            )

            if auto_approve_high_confidence:
                await self._auto_approve_high_confidence(batch_result.get("results", []))

            await self._update_rfp_progress(
                rfp_id=rfp_id,
                total_questions=len(questions),
                answered=batch_result.get("successful", 0),
            )

            return {
                **batch_result,
                "rfp_id": rfp_id,
                "auto_approved": auto_approve_high_confidence,
            }
        except Exception as exc:
            logger.exception("RFP answer generation failed rfp_id=%s", rfp_id)
            return {
                "success": False,
                "error": f"RFP answer generation failed: {exc}",
                "rfp_id": rfp_id,
            }

    # ------------------------------------------------------------------
    # Regeneration and compliance helpers
    # ------------------------------------------------------------------

    async def regenerate_answer(
        self,
        question_id: str,
        question_text: str,
        organization_id: str,
        previous_answer: Optional[str] = None,
        user_feedback: Optional[str] = None,
        tone: str = "standard",
    ) -> Dict[str, Any]:
        try:
            context_result = await self._get_context(
                question_text=question_text,
                organization_id=organization_id,
                rfp_id=await self._get_question_rfp_id(question_id),
            )
            context = context_result.get("context", "")

            if previous_answer:
                context += f"\n\nPrevious answer to improve:\n{previous_answer}"
            if user_feedback:
                context += f"\n\nReviewer feedback:\n{user_feedback}"

            answer_result = await asyncio.wait_for(
                self.ai_service.generate_answer(
                    question=question_text,
                    context=_limit_context(context),
                    tone=tone,
                ),
                timeout=ANSWER_TIMEOUT_SECONDS,
            )

            return {
                "success": True,
                "question_id": question_id,
                "answer": answer_result["answer"],
                "confidence": answer_result.get("confidence"),
                "red_flags": answer_result.get("red_flags"),
                "sources": context_result.get("sources", []),
                "is_regeneration": True,
            }
        except Exception as exc:
            logger.exception("Regeneration failed question_id=%s", question_id)
            return {"success": False, "error": f"Regeneration failed: {exc}"}

    async def improve_answer_compliance(
        self,
        question_id: str,
        current_answer: str,
        compliance_requirements: List[str],
    ) -> Dict[str, Any]:
        try:
            compliance_result = await self.ai_service.check_compliance(
                answer=current_answer,
                requirements=compliance_requirements,
            )
            return {
                "success": True,
                "question_id": question_id,
                "compliance_status": compliance_result.get("status"),
                "met_requirements": compliance_result.get("met_requirements", []),
                "missing_requirements": compliance_result.get("missing_requirements", []),
                "suggestions": compliance_result.get("suggestions", ""),
                "needs_improvement": compliance_result.get("status") != "Yes",
            }
        except Exception as exc:
            return {"success": False, "error": f"Compliance check failed: {exc}"}

    async def get_answer_statistics(self, rfp_id: str) -> Dict[str, Any]:
        try:
            answers_response = await _to_thread(
                lambda: supabase.table("answers").select("*").eq("rfp_id", rfp_id).execute()
            )
            answers = answers_response.data if answers_response.data else []

            total = len(answers)
            statuses: Dict[str, int] = {}
            avg_confidence = 0.0

            for answer in answers:
                status = answer.get("status", "unknown")
                statuses[status] = statuses.get(status, 0) + 1
                avg_confidence += float(answer.get("confidence_score", 0) or 0)

            if total:
                avg_confidence /= total

            return {
                "rfp_id": rfp_id,
                "total_answers": total,
                "by_status": statuses,
                "average_confidence": avg_confidence,
                "needs_review": statuses.get("ai_draft", 0)
                + statuses.get("ai_drafted", 0)
                + statuses.get("needs_review", 0),
                "approved": statuses.get("approved", 0),
            }
        except Exception as exc:
            return {"error": str(exc), "rfp_id": rfp_id}

    # ------------------------------------------------------------------
    # Pipeline internals
    # ------------------------------------------------------------------

    async def _generate_one(
        self,
        question: Dict[str, Any],
        organization_id: str,
        tone: str,
        save_to_db: bool,
        auth_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        question_id = str(question.get("id") or question.get("question_id") or "")
        question_text = _clean_text(question.get("question_text") or question.get("text") or question.get("question"))
        compliance_requirements = question.get("compliance_requirements")

        if not question_id:
            return {"success": False, "question_id": None, "error": "Question ID missing"}
        if not question_text:
            return {"success": False, "question_id": question_id, "error": "Question text missing"}

        rfp_id = question.get("rfp_id") or await self._get_question_rfp_id(question_id)

        context_result = await self._get_context(
            question_text=question_text,
            organization_id=organization_id,
            rfp_id=rfp_id,
        )
        context = context_result.get("context", "")
        sources = context_result.get("sources", [])
        has_context = context_result.get("has_context", False)
        context_confidence = context_result.get("confidence", "low")

        # Fetch RFP grounding text for this question
        rfp_grounding = ""
        if rfp_id:
            rfp_grounding = await self._get_rfp_grounding(question_text, rfp_id)
        if rfp_grounding:
            context = f"[From the RFP document]\n{rfp_grounding}\n\n[From Knowledge Base]\n{context}"
            has_context = True  # RFP grounding counts as context

        if not has_context:
            context = ""

        compliance_text = None
        if isinstance(compliance_requirements, list):
            compliance_text = "\n".join(_clean_text(item) for item in compliance_requirements if _clean_text(item))
        elif compliance_requirements:
            compliance_text = _clean_text(compliance_requirements)

        limited_context = _limit_context(context)

        # Exact-match response cache: identical (question, context, tone,
        # compliance, model) reuses the prior generation instead of paying for a
        # fresh NVIDIA NIM call. Conservative — only byte-identical inputs hit.
        cache_key = cache.make_key(
            "answer",
            question_text,
            limited_context,
            (tone or "standard").lower(),
            compliance_text or "",
            getattr(settings, "NVIDIA_MODEL", ""),
        )
        cached_from = False
        semantic_cached = False
        _tone_key = (tone or "standard").lower()
        answer_result = cache.get(cache_key)
        if isinstance(answer_result, dict) and answer_result.get("answer"):
            cached_from = True
        else:
            # Semantic cache: reuse a near-identical question's generation (same
            # org + tone) before paying for a fresh NIM call. Grounding/citation
            # checks below still re-run against THIS request's context.
            q_emb = await self._question_embedding(question_text)
            sem = semantic_cache.lookup(organization_id, _tone_key, q_emb) if q_emb else None
            if isinstance(sem, dict) and sem.get("answer"):
                answer_result = sem
                cached_from = True
                semantic_cached = True
            else:
                async with self._answer_sem:
                    answer_result = await asyncio.wait_for(
                        self.ai_service.generate_answer(
                            question=question_text,
                            context=limited_context,
                            tone=tone,
                            compliance_requirements=compliance_text,
                            priority=question.get("priority"),
                        ),
                        timeout=ANSWER_TIMEOUT_SECONDS,
                    )
                if isinstance(answer_result, dict) and answer_result.get("answer"):
                    cache.set(cache_key, answer_result, getattr(settings, "LLM_CACHE_TTL_SECONDS", 86400))
                    if q_emb:
                        semantic_cache.store(organization_id, _tone_key, q_emb, answer_result)

        answer_result = answer_result or {}
        confidence = answer_result.get("confidence") or context_confidence
        red_flags = answer_result.get("red_flags", "None")
        answer_text = answer_result.get("answer", "")

        # Citation / grounding verification (AI_CITATION_VERIFICATION):
        # An answer produced with NO retrieved reference context is ungrounded by
        # construction — the model wrote a generic response. Such an answer must
        # never pass as high-confidence or be auto-approved, so we cap confidence
        # and force human review. This is the core hallucination guard for a tool
        # whose wrong answers carry commercial/compliance consequences.
        verify_citations = bool(getattr(settings, "AI_CITATION_VERIFICATION", True))
        grounding = "grounded" if has_context else "ungrounded"
        if verify_citations and not has_context and str(confidence).lower() == "high":
            confidence = "Medium"

        # Verify cited sources actually appear in the retrieved context; drop any
        # that don't (an unverifiable citation is a hallucinated one).
        candidate_sources = sources or answer_result.get("sources", [])
        if verify_citations and has_context and candidate_sources:
            final_sources, citations_dropped = self._verify_citations(candidate_sources, limited_context)
        else:
            final_sources, citations_dropped = candidate_sources, 0

        confidence_score = self._confidence_to_score(confidence)
        review_threshold = float(getattr(settings, "AI_CONFIDENCE_REVIEW_THRESHOLD", 0.6))

        # Prompt-injection signal: if the source question text contains known
        # injection patterns, force human review (the fenced prompt already
        # prevents the model from acting on it — this surfaces it to a human).
        injection_flags = prompt_guard.detect(question_text)

        needs_review = (
            confidence_score < review_threshold
            or "failed" in answer_text.lower()
            or (red_flags and str(red_flags).lower() not in {"none", "no", "n/a", "na"})
            or (verify_citations and not has_context)
            or bool(injection_flags)
            # All cited sources failed verification despite having context.
            or (verify_citations and has_context and bool(candidate_sources) and not final_sources)
        )

        result = {
            "success": True,
            "question_id": question_id,
            "rfp_id": rfp_id,
            "question_text": question_text,
            "answer": answer_text,
            "confidence": confidence,
            "confidence_score": confidence_score,
            "grounding": grounding,
            "red_flags": red_flags,
            "injection_flags": injection_flags,
            "sources": final_sources,
            "citations_dropped": citations_dropped,
            "has_knowledge_base_context": has_context,
            "section_name": question.get("section_name") or question.get("section") or "",
            "priority": question.get("priority") or "",
            "tone": tone,
            "generated_at": None,
            "needs_review": needs_review,
            "cached": cached_from,
            "semantic_cached": semantic_cached,
            "latency_ms": round((time.monotonic() - started) * 1000),
        }

        if save_to_db:
            await self._save_answer(result, tone, has_context)

        return result

    async def _get_context(
        self,
        question_text: str,
        organization_id: str,
        rfp_id: Optional[str],
    ) -> Dict[str, Any]:
        async with self._context_sem:
            try:
                return await asyncio.wait_for(
                    self.rag_service.get_context_for_question(
                        question=question_text,
                        organization_id=organization_id,
                        rfp_id=rfp_id,
                    ),
                    timeout=RAG_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                logger.warning("RAG context lookup failed/slow: %s", exc)
                return {
                    "has_context": False,
                    "context": "",
                    "sources": [],
                    "confidence": "low",
                    "error": str(exc),
                }

    async def _get_question_rfp_id(self, question_id: str) -> Optional[str]:
        try:
            res = await _to_thread(
                lambda: supabase.table("questions").select("rfp_id").eq("id", question_id).limit(1).execute()
            )
            if res.data:
                return res.data[0].get("rfp_id")
        except Exception:
            return None
        return None

    async def _get_rfp_grounding(self, question_text: str, rfp_id: str) -> str:
        """Fetch the RFP text chunks most relevant to this question."""
        try:
            res = await _to_thread(
                lambda: supabase.table("rfp_chunks").select("chunk_text, chunk_index").eq("rfp_id", rfp_id).execute()
            )
            chunks = res.data or []
            if not chunks:
                return ""

            # Simple keyword overlap scoring (fast, no embedding needed)
            q_words = set(question_text.lower().split())
            scored = []
            for chunk in chunks:
                chunk_text = chunk.get("chunk_text", "")
                chunk_words = set(chunk_text.lower().split())
                overlap = len(q_words & chunk_words)
                scored.append((overlap, chunk_text))

            scored.sort(reverse=True)
            # Take top 3 most relevant chunks
            top = [text for _, text in scored[:3] if text.strip()]
            return "\n\n".join(top)[:3000]
        except Exception:
            return ""

    async def _save_answer(self, result: Dict[str, Any], tone: str, has_context: bool) -> None:
        rfp_id = result.get("rfp_id")
        if not rfp_id:
            rfp_id = await self._get_question_rfp_id(result["question_id"])
        answer_data = {
            "question_id": result["question_id"],
            "answer_text": result["answer"],
            "rfp_id": rfp_id,  # Include rfp_id in the answer data
            "confidence_score": result.get("confidence_score", self._confidence_to_score(result.get("confidence"))),
            "sources": result.get("sources", []),
            "status": "needs_review" if result.get("needs_review") else "ai_draft",
            "metadata": {
                "tone": tone,
                "has_context": has_context,
                "grounding": result.get("grounding", "grounded" if has_context else "ungrounded"),
                "red_flags": result.get("red_flags", "None"),
                "injection_flagged": bool(result.get("injection_flags")),
                "citations_dropped": result.get("citations_dropped", 0),
                "latency_ms": result.get("latency_ms"),
            },
        }

        saved = False
        try:
            db_result = await _retry_db_write(
                f"Answer insert question_id={result['question_id']}",
                lambda: supabase.table("answers").insert(answer_data).execute(),
            )
            if db_result.data:
                result["answer_id"] = db_result.data[0].get("id")
                result["generated_at"] = db_result.data[0].get("created_at")
                saved = True
        except Exception as insert_error:
            logger.warning("Insert answer failed; trying update existing: %r", insert_error)
            try:
                existing = await _to_thread(
                    lambda: supabase.table("answers")
                    .select("id")
                    .eq("question_id", result["question_id"])
                    .limit(1)
                    .execute()
                )
                if existing.data:
                    answer_id = existing.data[0]["id"]
                    updated = await _retry_db_write(
                        f"Answer update answer_id={answer_id}",
                        lambda: supabase.table("answers").update(answer_data).eq("id", answer_id).execute(),
                    )
                    result["answer_id"] = answer_id
                    if updated.data:
                        result["generated_at"] = updated.data[0].get("updated_at") or updated.data[0].get("created_at")
                    saved = True
                else:
                    result["db_save_error"] = str(insert_error)
            except Exception as update_error:
                logger.warning("Answer save failed: %r", update_error)
                result["db_save_error"] = str(update_error)

        if saved:
            try:
                await _retry_db_write(
                    f"Question status update question_id={result['question_id']}",
                    lambda: supabase.table("questions")
                    .update({"status": "answered"})
                    .eq("id", result["question_id"])
                    .execute(),
                    attempts=2,
                )
            except Exception as status_error:
                logger.warning(
                    "Question status update failed question_id=%s error=%r",
                    result["question_id"],
                    status_error,
                )

    async def _auto_approve_high_confidence(self, results: List[Dict[str, Any]]) -> None:
        tasks = []
        for result in results:
            if str(result.get("confidence", "")).lower() == "high" and result.get("answer_id"):
                tasks.append(
                    _to_thread(
                        lambda answer_id=result["answer_id"]: supabase.table("answers")
                        .update({"status": "approved"})
                        .eq("id", answer_id)
                        .execute()
                    )
                )
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _update_rfp_progress(self, rfp_id: str, total_questions: int, answered: int) -> None:
        try:
            progress = (answered / total_questions * 100) if total_questions else 0
            await _to_thread(
                lambda: supabase.table("rfps")
                .update(
                    {
                        "progress": progress,
                        "total_questions": total_questions,
                        "answered_questions": answered,
                    }
                )
                .eq("id", rfp_id)
                .execute()
            )
        except Exception as exc:
            logger.warning("Error updating RFP progress: %s", exc)

    # ------------------------------------------------------------------
    # Small utilities
    # ------------------------------------------------------------------

    def _normalize_question_list(self, questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen = set()
        normalized = []
        for question in questions:
            qid = str(question.get("id") or question.get("question_id") or "")
            if not qid or qid in seen:
                continue
            seen.add(qid)
            normalized.append(question)
        return normalized

    async def _question_embedding(self, question_text: str) -> Optional[List[float]]:
        """Embed the question for semantic-cache lookup (itself exact-cached). Fail-open."""
        try:
            return await asyncio.wait_for(
                embedding_service.generate_embedding(question_text, task_type="query"),
                timeout=RAG_TIMEOUT_SECONDS,
            )
        except Exception:
            return None

    def _confidence_to_score(self, confidence: Optional[str]) -> float:
        confidence_map = {"high": 0.9, "medium": 0.7, "low": 0.4}
        return confidence_map.get(str(confidence or "").lower(), 0.6)

    def _verify_citations(self, sources: List[Dict[str, Any]], context: str) -> Tuple[List[Dict[str, Any]], int]:
        """
        Keep only sources whose title or filename actually appears in the
        retrieved context the model was given. Returns (verified_sources,
        dropped_count). A source absent from the context is an unverifiable
        citation and is dropped.
        """
        if not sources or not context:
            return list(sources or []), 0
        ctx = context.lower()
        verified: List[Dict[str, Any]] = []
        dropped = 0
        for s in sources:
            if not isinstance(s, dict):
                dropped += 1
                continue
            title = str(s.get("title") or s.get("source") or "").strip().lower()
            fname = str(s.get("filename") or s.get("file_name") or "").strip().lower()
            if (title and title in ctx) or (fname and fname in ctx):
                verified.append(s)
            else:
                dropped += 1
        return verified, dropped


answer_generator_service = AnswerGeneratorService()
