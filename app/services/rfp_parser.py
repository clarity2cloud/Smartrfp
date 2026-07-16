import asyncio
import logging
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, cast

from app.core.database import supabase
from app.services.ai_service import ai_service
from app.services.document_service import document_service
from app.utils.critical_dates import (
    extract_critical_dates_from_text,
    normalize_critical_dates,
)

logger = logging.getLogger(__name__)

# Common words excluded from keyword-based page scoring.
_PAGE_STOPWORDS = {
    "the",
    "and",
    "for",
    "that",
    "with",
    "will",
    "you",
    "how",
    "what",
    "are",
    "your",
    "this",
    "have",
    "can",
    "from",
    "all",
    "any",
    "been",
    "including",
    "ensure",
    "provide",
    "describe",
    "approach",
    "shall",
    "must",
    "should",
    "would",
    "could",
    "which",
    "when",
    "where",
    "their",
    "they",
    "them",
    "also",
    "such",
    "both",
    "does",
    "did",
    "has",
    "had",
    "its",
    "our",
    "use",
    "make",
    "take",
    "give",
    "into",
    "over",
    "under",
    "more",
    "than",
    "only",
    "each",
    "about",
    "detail",
    "system",
    "software",
    "service",
    "data",
    "project",
    "work",
    "process",
}


def _normalize_for_match(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().lower()


# Estimates (source_file_name, source_page_number) for a question given
# (question_text, context, evidence).
SourceEstimator = Callable[[str, str, str], Tuple[Optional[str], Optional[int]]]


class RFPParserService:
    """Service for parsing and analyzing RFP documents."""

    def __init__(self):
        self.doc_service = document_service
        self.ai_service = ai_service

    async def _insert_question_row(self, row: Dict[str, Any], rfp_id: Optional[str]) -> bool:
        def _do_insert() -> Any:
            return supabase.table("questions").insert(row).execute()

        last_exc: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                await asyncio.to_thread(_do_insert)
                return True
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Question insert failed for RFP %s attempt=%d/3 error_type=%s error=%r",
                    rfp_id,
                    attempt,
                    type(exc).__name__,
                    exc,
                )
                if attempt < 3:
                    await asyncio.sleep(1.5 * attempt)

        logger.error("Question insert permanently failed for RFP %s: %r", rfp_id, last_exc)
        return False

    async def _mark_extracted(self, rfp_id: Optional[str], metadata: Dict[str, Any]) -> None:
        if not rfp_id:
            return
        try:

            await asyncio.to_thread(
                lambda: supabase.table("rfps")
                .update({"status": "extracted", "metadata": metadata})
                .eq("id", rfp_id)
                .execute()
            )
        except Exception as exc:
            logger.warning("Failed to mark RFP %s as extracted: %s", rfp_id, exc)

    async def _store_rfp_chunks(self, rfp_id: str, cleaned_text: str) -> None:
        """Store chunks for answer grounding (graceful if table missing)."""
        try:
            chunks = self.doc_service.chunk_text(cleaned_text, chunk_size=2000, overlap=200)

            chunk_rows = [
                {"rfp_id": rfp_id, "chunk_text": c["text"], "chunk_index": c["chunk_index"]} for c in chunks
            ]

            def _do_insert() -> Any:
                # insert() is typed for a single row; the list is passed through
                # unchanged (cast keeps the existing runtime behavior intact).
                return supabase.table("rfp_chunks").insert(cast(Dict[Any, Any], chunk_rows)).execute()

            await asyncio.to_thread(_do_insert)
        except Exception:
            pass  # rfp_chunks table may not exist yet

    async def _insert_rows(self, rows: List[Dict[str, Any]], rfp_id: Optional[str]) -> int:
        if not rows:
            return 0
        inserted = 0
        for row in rows:
            if await self._insert_question_row(row, rfp_id):
                inserted += 1
        return inserted

    def _build_question_row(
        self,
        q: Dict[str, Any],
        rfp_id: Optional[str],
        question_number: int,
        src_file: Optional[str],
        src_page: Optional[int],
    ) -> Dict[str, Any]:
        return {
            "rfp_id": rfp_id,
            "question_text": (q.get("question_text") or "")[:10000],
            "question_number": f"Q{question_number}",
            "priority": q.get("priority", "Optional"),
            "section_name": q.get("section_name") or q.get("section", "General"),
            "source_file_name": src_file,
            "source_page_number": src_page,
            "status": "new",
        }

    def _make_chunk_saver(
        self,
        rfp_id: Optional[str],
        question_start_index: int,
        estimate_source: SourceEstimator,
    ) -> Tuple[Callable[[List[Dict[str, Any]]], Awaitable[None]], Dict[str, int]]:
        """Build the streaming chunk-persistence callback plus its counters."""
        state = {"inserted": 0, "counter": max(1, int(question_start_index or 1))}
        insert_lock = asyncio.Lock()

        async def _save_chunk(chunk_questions: List[Dict[str, Any]]) -> None:
            normalized = self.ai_service._normalize_questions(chunk_questions)
            if not normalized:
                return
            rows: List[Dict[str, Any]] = []
            async with insert_lock:
                for q in normalized:
                    q_text = q.get("question_text") or ""
                    q_context = q.get("context") or ""
                    q_evidence = q.get("evidence") or ""
                    src_file, src_page = estimate_source(q_text, q_context, q_evidence)
                    rows.append(self._build_question_row(q, rfp_id, state["counter"], src_file, src_page))
                    state["counter"] += 1
            state["inserted"] += await self._insert_rows(rows, rfp_id)

        return _save_chunk, state

    def _merge_critical_dates(self, classification: Any, cleaned_text: str) -> Any:
        """Ensure critical_dates are always present + parsed (ISO where possible)."""
        extracted = extract_critical_dates_from_text(cleaned_text)
        llm_cd = classification.get("critical_dates") if isinstance(classification, dict) else {}
        merged_cd = {**extracted, **{k: v for k, v in normalize_critical_dates(llm_cd).items() if v}}
        if isinstance(classification, dict):
            classification["critical_dates"] = merged_cd
        return classification

    def _enhance_questions(
        self,
        questions: List[Dict[str, Any]],
        estimate_source: SourceEstimator,
    ) -> List[Dict[str, Any]]:
        """Enhance questions with additional metadata."""
        enhanced_questions = []
        for idx, q in enumerate(questions):
            q_text = q.get("question_text", "")
            q_context = q.get("context", "")
            q_evidence = q.get("evidence", "")
            src_file, src_page = estimate_source(q_text, q_context, q_evidence)

            enhanced_questions.append(
                {
                    "question_number": q.get("question_number", f"Q{idx + 1}"),
                    "question_text": q_text,
                    "priority": q.get("priority", "Optional"),
                    "section_name": q.get("section_name") or q.get("section", "General"),  # Support both keys
                    "context": q_context,
                    "evidence": q_evidence,
                    "source_file_name": src_file,  # Track source PDF
                    "source_page_number": src_page,
                    "status": "new",
                    "confidence_score": None,
                    "answer": None,
                    "order_index": idx,
                }
            )
        return enhanced_questions

    async def _backfill_question_sources(
        self,
        rfp_id: str,
        enhanced_questions: List[Dict[str, Any]],
        estimate_source: SourceEstimator,
    ) -> None:
        """Backfill source info for questions already inserted via chunk streaming."""
        try:

            by_text = {
                self.doc_service.clean_text(q.get("question_text", "")).lower(): q for q in enhanced_questions
            }

            def _fetch_questions() -> Any:
                return (
                    supabase.table("questions")
                    .select("id,question_number,question_text,source_file_name,source_page_number")
                    .eq("rfp_id", rfp_id)
                    .execute()
                )

            q_res = await asyncio.to_thread(_fetch_questions)
            for row in q_res.data or []:
                q_text = row.get("question_text") or ""
                normalized = self.doc_service.clean_text(q_text).lower()
                match = by_text.get(normalized)
                if not match:
                    best_match = None
                    best_score = 0.0
                    for candidate in enhanced_questions:
                        score = self._calculate_similarity(
                            normalized,
                            self.doc_service.clean_text(candidate.get("question_text", "")).lower(),
                        )
                        if score > best_score:
                            best_score = score
                            best_match = candidate
                    match = best_match if best_score >= 0.75 else {}
                q_context = (match.get("context") if isinstance(match, dict) else "") or ""
                q_evidence = (match.get("evidence") if isinstance(match, dict) else "") or ""
                src_file, src_page = estimate_source(q_text, q_context, q_evidence)
                updates: Dict[str, Any] = {}
                if src_file and not row.get("source_file_name"):
                    updates["source_file_name"] = src_file
                if src_page and row.get("source_page_number") != src_page:
                    updates["source_page_number"] = src_page
                if updates:

                    def _apply_update(rid: Any = row["id"], upd: Dict[str, Any] = updates) -> Any:
                        return supabase.table("questions").update(upd).eq("id", rid).execute()

                    await asyncio.to_thread(_apply_update)
        except Exception as exc:
            logger.warning("Failed to backfill question source info rfp=%s: %s", rfp_id, exc)

    def _record_parse_time(self, result: Dict[str, Any], rfp_id: Optional[str], parse_start: float) -> None:
        parse_ms = round((time.monotonic() - parse_start) * 1000)
        result["parse_time_ms"] = parse_ms
        result["document_metadata"]["parse_time_ms"] = parse_ms
        logger.info(
            "RFP parsed | rfp_id=%s pages=%d questions=%d time=%.1fs",
            rfp_id,
            result["document_metadata"].get("num_pages", 0),
            result["total_questions"],
            parse_ms / 1000,
        )

    def _make_page_estimator(
        self,
        page_texts: List[str],
        cleaned_text: str,
        chars_per_page: int,
        num_pages: int,
    ) -> Callable[[str, str, str], Optional[int]]:
        """Build the page-estimation helper for a single-document parse."""

        def _estimate_page_from_pages(question_text: str, context: str, evidence: str) -> Optional[int]:
            search_text = _normalize_for_match(evidence or context or question_text)
            if not search_text:
                return None
            needle = search_text[:200]
            for idx, page_text in enumerate(page_texts):
                if needle and needle in _normalize_for_match(page_text):
                    return idx + 1
            return None

        def _keyword_score_page(text: str) -> Optional[int]:
            words = [w for w in re.findall(r"\b[a-z]{4,}\b", text.lower()) if w not in _PAGE_STOPWORDS]
            if not words or not page_texts:
                return None
            best_page, best_score = None, 0
            for idx, pt in enumerate(page_texts):
                pt_lower = pt.lower()
                score = sum(1 for w in words if w in pt_lower)
                if score > best_score:
                    best_score, best_page = score, idx + 1
            return best_page if best_score >= 2 else None

        def _estimate_page(question_text: str, context: str, evidence: str) -> Optional[int]:
            page = _estimate_page_from_pages(question_text, context, evidence)
            if page:
                return page
            page = _keyword_score_page(evidence or question_text)
            if page:
                return page
            if evidence:
                pos = cleaned_text.find(evidence[:80])
                if pos >= 0 and chars_per_page > 0 and num_pages > 0:
                    return min((pos // chars_per_page) + 1, num_pages)
            return None

        return _estimate_page

    async def parse_rfp_document(
        self,
        file_content: bytes,
        filename: str,
        rfp_id: Optional[str] = None,
        question_start_index: int = 1,
    ) -> Dict[str, Any]:
        """
        Complete RFP parsing pipeline.

        Args:
            file_content: Raw file bytes
            filename: Original filename
            rfp_id: Optional RFP ID for reference

        Returns:
            Dictionary with parsed data including questions, metadata, and analysis
        """
        result: Dict[str, Any] = {
            "success": False,
            "rfp_id": rfp_id,
            "filename": filename,
            "document_metadata": {},
            "classification": {},
            "questions": [],
            "total_questions": 0,
            "errors": [],
        }

        try:
            parse_start = time.monotonic()

            # Step 1: Extract text — vision callback enabled for image pages
            extraction_result = await self.doc_service.extract_text_from_file(
                file_content,
                filename,
                # vision_callback omitted — image pages are OCR'd, not sent to vision LLM
            )

            if not extraction_result["success"]:
                result["errors"].append(f"Text extraction failed: {extraction_result['error']}")
                return result

            raw_text = extraction_result["text"]
            page_texts = extraction_result.get("page_texts") or []
            result["document_metadata"] = extraction_result["metadata"]

            # Step 2: Clean text
            cleaned_text = self.doc_service.clean_text(raw_text)

            # Mark extraction complete before LLM steps.
            await self._mark_extracted(rfp_id, result["document_metadata"])

            # Store chunks for answer grounding (graceful if table missing)
            if rfp_id:
                await self._store_rfp_chunks(rfp_id, cleaned_text)

            if not cleaned_text or len(cleaned_text) < 100:
                result["errors"].append("Document appears to be empty or too short")
                return result

            # Step 3 + 4: Classify and extract questions IN PARALLEL
            num_pages = result["document_metadata"].get("num_pages", 0)
            chars_per_page = len(cleaned_text) // max(num_pages, 1)

            # Page estimation helpers — built before the chunk saver so pages are
            # written on first commit, not backfilled.
            estimate_page = self._make_page_estimator(page_texts, cleaned_text, chars_per_page, num_pages)

            def _estimate_source(q_text: str, q_context: str, q_evidence: str) -> Tuple[Optional[str], Optional[int]]:
                return filename, estimate_page(q_text, q_context, q_evidence)

            save_chunk, chunk_state = self._make_chunk_saver(rfp_id, question_start_index, _estimate_source)

            classification, questions = await asyncio.gather(
                self.ai_service.classify_document_sections(cleaned_text),
                self.ai_service.extract_questions(
                    cleaned_text,
                    num_pages=num_pages,
                    on_chunk=save_chunk if rfp_id else None,
                ),
            )
            # Ensure critical_dates are always present + parsed (ISO where possible).
            result["classification"] = self._merge_critical_dates(classification, cleaned_text)

            enhanced_questions = self._enhance_questions(questions, _estimate_source)

            inserted_count = chunk_state["inserted"]
            result["questions"] = enhanced_questions
            result["total_questions"] = inserted_count or len(enhanced_questions)
            if rfp_id and inserted_count:
                result["questions_persisted"] = True
                await self._backfill_question_sources(rfp_id, enhanced_questions, _estimate_source)
            result["success"] = True

            self._record_parse_time(result, rfp_id, parse_start)

            return result

        except Exception as e:
            result["errors"].append(f"RFP parsing error: {str(e)}")
            return result

    async def analyze_rfp_complexity(self, text: str) -> Dict[str, Any]:
        """
        Analyze the complexity of an RFP document.

        Args:
            text: Full document text

        Returns:
            Complexity analysis results
        """
        try:
            word_count = len(text.split())
            char_count = len(text)

            # Simple heuristic scoring
            complexity_score = 0

            # Length-based scoring
            if word_count > 10000:
                complexity_score += 3
            elif word_count > 5000:
                complexity_score += 2
            else:
                complexity_score += 1

            # Check for technical terms
            technical_terms = [
                "API",
                "SLA",
                "compliance",
                "security",
                "architecture",
                "integration",
                "scalability",
                "performance",
                "infrastructure",
            ]
            tech_count = sum(1 for term in technical_terms if term.lower() in text.lower())
            if tech_count > 10:
                complexity_score += 2
            elif tech_count > 5:
                complexity_score += 1

            # Determine complexity level
            if complexity_score >= 5:
                complexity = "High"
                estimated_time = "8-12 hours"
            elif complexity_score >= 3:
                complexity = "Medium"
                estimated_time = "4-8 hours"
            else:
                complexity = "Low"
                estimated_time = "2-4 hours"

            return {
                "complexity": complexity,
                "complexity_score": complexity_score,
                "word_count": word_count,
                "char_count": char_count,
                "estimated_response_time": estimated_time,
                "technical_term_count": tech_count,
            }

        except Exception as e:
            return {"complexity": "Unknown", "error": str(e)}

    async def extract_key_requirements(self, questions: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Extract and categorize key requirements from questions.

        Args:
            questions: List of extracted questions

        Returns:
            Categorized requirements
        """
        try:
            categorized: Dict[str, List[Dict[str, Any]]] = {"mandatory": [], "optional": []}

            for q in questions:
                priority = q.get("priority", "Optional").lower()

                if "mandatory" in priority:
                    categorized["mandatory"].append(q)
                else:
                    categorized["optional"].append(q)

            return {
                "total_mandatory": len(categorized["mandatory"]),
                "total_optional": len(categorized["optional"]),
                "categorized_questions": categorized,
            }

        except Exception as e:
            return {"error": str(e), "categorized_questions": {}}

    async def validate_rfp_completeness(self, rfp_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Validate if RFP parsing is complete and sufficient.

        Args:
            rfp_data: Parsed RFP data

        Returns:
            Validation results
        """
        validation: Dict[str, Any] = {"is_complete": True, "issues": [], "warnings": [], "score": 100}

        try:
            # Check if questions were extracted
            if rfp_data["total_questions"] == 0:
                validation["issues"].append("No questions extracted from document")
                validation["is_complete"] = False
                validation["score"] -= 50

            # Check if document metadata is present
            if not rfp_data.get("document_metadata"):
                validation["warnings"].append("Document metadata missing")
                validation["score"] -= 10

            # Check if classification worked
            if not rfp_data.get("classification"):
                validation["warnings"].append("Document classification incomplete")
                validation["score"] -= 10

            # Check for very few questions (might indicate parsing failure)
            if 0 < rfp_data["total_questions"] < 3:
                validation["warnings"].append("Very few questions extracted - parsing may be incomplete")
                validation["score"] -= 20

            # Check if any errors occurred
            if rfp_data.get("errors"):
                for error in rfp_data["errors"]:
                    validation["issues"].append(error)
                validation["score"] -= 15 * len(rfp_data["errors"])

            validation["score"] = max(0, validation["score"])

            return validation

        except Exception as e:
            return {"is_complete": False, "issues": [f"Validation error: {str(e)}"], "warnings": [], "score": 0}

    async def re_extract_questions(
        self, text: str, existing_questions: List[Dict[str, Any]], user_feedback: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Re-extract questions with user feedback for improvement.

        Args:
            text: Document text
            existing_questions: Previously extracted questions
            user_feedback: Optional user feedback on what's missing

        Returns:
            New list of questions
        """
        try:
            # This could be enhanced to use user feedback in the prompt
            new_questions = await self.ai_service.extract_questions(text)

            # Preserve any manual edits from existing questions
            # by matching on question text similarity
            for new_q in new_questions:
                for existing_q in existing_questions:
                    if (
                        self._calculate_similarity(new_q.get("question_text", ""), existing_q.get("question_text", ""))
                        > 0.8
                    ):
                        # Preserve manual edits
                        if existing_q.get("answer"):
                            new_q["answer"] = existing_q["answer"]
                        if existing_q.get("status") != "pending":
                            new_q["status"] = existing_q["status"]

            return new_questions

        except Exception:
            return existing_questions

    def _calculate_similarity(self, text1: str, text2: str) -> float:
        """Simple text similarity calculation."""
        # Basic similarity - count matching words
        words1 = set(text1.lower().split())
        words2 = set(text2.lower().split())

        if not words1 or not words2:
            return 0.0

        intersection = words1.intersection(words2)
        union = words1.union(words2)

        return len(intersection) / len(union)

    async def _extract_source_files(
        self,
        files: List[Dict[str, Any]],
        rfp_id: Optional[str],
        result: Dict[str, Any],
    ) -> Tuple[List[str], Dict[str, List[str]]]:
        """Extract text from every source file, recording metadata and errors on result."""
        combined_parts: List[str] = []
        page_texts_by_file: Dict[str, List[str]] = {}
        for idx, file_info in enumerate(files):
            fname = file_info["filename"]
            fsize = len(file_info.get("content", b"")) / (1024 * 1024)
            logger.info(f"[{rfp_id}] Extracting text from file {idx+1}/{len(files)}: {fname} ({fsize:.2f} MB)")

            extraction_result = await self.doc_service.extract_text_from_file(
                file_info["content"],
                file_info["filename"],
                # vision_callback omitted — image pages are OCR'd, not sent to vision LLM
            )

            if extraction_result.get("success"):
                pages = extraction_result.get("metadata", {}).get("num_pages", 0)
                chars = len(extraction_result.get("text", ""))
                logger.info(f"[{rfp_id}] File {fname} extracted: {pages} pages, {chars} chars")

            if not extraction_result["success"]:
                result["errors"].append(
                    f"Text extraction failed for '{file_info['filename']}': "
                    f"{extraction_result.get('error', 'unknown error')}"
                )
                continue

            combined_parts.append(f"\n\n--- Document: {file_info['filename']} ---\n\n{extraction_result['text']}")
            page_texts_by_file[file_info["filename"]] = extraction_result.get("page_texts") or []
            result["document_metadata"]["files"].append(
                {"filename": file_info["filename"], **extraction_result.get("metadata", {})}
            )
        return combined_parts, page_texts_by_file

    def _compute_file_page_info(
        self, cleaned_text: str, files_meta: List[Dict[str, Any]]
    ) -> List[Tuple[str, int, int, int]]:
        """Compute [(filename, start_char, chars_per_page, num_pages)] from document markers."""
        file_page_info: List[Tuple[str, int, int, int]] = []
        for fmeta in files_meta:
            fname = fmeta.get("filename", "")
            num_pages_f = fmeta.get("num_pages", 0)
            marker = f"--- Document: {fname} ---"
            marker_pos = cleaned_text.find(marker)
            if marker_pos >= 0:
                next_marker = cleaned_text.find("--- Document:", marker_pos + len(marker))
                file_end = next_marker if next_marker >= 0 else len(cleaned_text)
                file_chars = file_end - marker_pos
                cpp = file_chars // max(num_pages_f, 1)
                file_page_info.append((fname, marker_pos, cpp, num_pages_f))
        return file_page_info

    def _make_source_estimator(
        self,
        page_texts_by_file: Dict[str, List[str]],
        cleaned_text: str,
        file_page_info: List[Tuple[str, int, int, int]],
        file_names: List[str],
        primary_filename: Optional[str],
    ) -> SourceEstimator:
        """Build the (file, page) estimator for a multi-document parse."""

        def _estimate_page_for_file(fname: str, question_text: str, context: str, evidence: str) -> Optional[int]:
            pts = page_texts_by_file.get(fname) or []
            # 1. Exact phrase match
            search_text = _normalize_for_match(evidence or context or question_text)
            if search_text:
                needle = search_text[:200]
                for idx, page_text in enumerate(pts):
                    if needle in _normalize_for_match(page_text):
                        return idx + 1
            # 2. Keyword scoring
            words = [
                w
                for w in re.findall(r"\b[a-z]{4,}\b", (evidence or question_text).lower())
                if w not in _PAGE_STOPWORDS
            ]
            if words and pts:
                best_page, best_score = None, 0
                for idx, pt in enumerate(pts):
                    pt_lower = pt.lower()
                    score = sum(1 for w in words if w in pt_lower)
                    if score > best_score:
                        best_score, best_page = score, idx + 1
                if best_page and best_score >= 2:
                    return best_page
            # 3. Char position using evidence
            if evidence:
                pos = cleaned_text.find(evidence[:80])
                if pos >= 0 and file_page_info:
                    for fn, start, cpp, np_ in file_page_info:
                        if fn == fname and cpp > 0 and np_ > 0:
                            return min(((pos - start) // cpp) + 1, np_)
            return None

        def _estimate_source(question_text: str, context: str, evidence: str) -> Tuple[str, Optional[int]]:
            """Estimate which file and page a question came from."""
            if primary_filename:
                fn = primary_filename
                page = _estimate_page_for_file(fn, question_text, context, evidence)
                return fn, page

            # Multiple files — try each file
            for fn in file_names:
                page = _estimate_page_for_file(fn, question_text, context, evidence)
                if page is not None:
                    return fn, page

            return file_names[0] if file_names else "merged", None

        return _estimate_source

    async def parse_multiple_documents(
        self,
        files: List[Dict[str, Any]],
        rfp_id: Optional[str] = None,
        question_start_index: int = 1,
    ) -> Dict[str, Any]:
        """
        Extract text from multiple files, merge them into a single document,
        and run the full RFP parsing pipeline on the combined text.
        All files are treated as parts of one single RFP.

        Args:
            files: List of dicts with keys 'content' (bytes), 'filename' (str), 'file_type' (str)
            rfp_id: Optional RFP ID for reference

        Returns:
            Dictionary with parsed data identical to parse_rfp_document output,
            plus a 'combined_text' key containing the merged document text.
        """
        result: Dict[str, Any] = {
            "success": False,
            "rfp_id": rfp_id,
            "filenames": [f["filename"] for f in files],
            "document_metadata": {"files": []},
            "classification": {},
            "questions": [],
            "total_questions": 0,
            "combined_text": "",
            "errors": [],
        }

        try:
            parse_start = time.monotonic()

            # STEP 1: parse_multiple_documents started
            logger.info(f"STEP 1: parse_multiple_documents started | rfp_id={rfp_id} | files={len(files)}")

            combined_parts, page_texts_by_file = await self._extract_source_files(files, rfp_id, result)

            if not combined_parts:
                result["errors"].append("No text could be extracted from any of the provided files")
                return result

            raw_text = "\n\n".join(combined_parts)
            cleaned_text = self.doc_service.clean_text(raw_text)

            if not cleaned_text or len(cleaned_text) < 100:
                result["errors"].append("Combined document is empty or too short after cleaning")
                return result

            result["combined_text"] = cleaned_text

            # Mark extraction complete before LLM steps.
            await self._mark_extracted(rfp_id, result["document_metadata"])

            # Classify and extract questions from merged text — in parallel
            total_pages = sum(f.get("num_pages", 0) for f in result["document_metadata"].get("files", []))
            file_names = [f["filename"] for f in files]
            primary_filename = file_names[0] if len(file_names) == 1 else None

            # Page estimation helpers — built before the chunk saver so page numbers
            # are written on first commit, not backfilled.
            file_page_info = self._compute_file_page_info(
                cleaned_text, result["document_metadata"].get("files", [])
            )
            estimate_source = self._make_source_estimator(
                page_texts_by_file, cleaned_text, file_page_info, file_names, primary_filename
            )

            save_chunk, chunk_state = self._make_chunk_saver(rfp_id, question_start_index, estimate_source)

            classification, questions = await asyncio.gather(
                self.ai_service.classify_document_sections(cleaned_text),
                self.ai_service.extract_questions(
                    cleaned_text,
                    num_pages=total_pages,
                    on_chunk=save_chunk if rfp_id else None,
                ),
            )
            result["classification"] = self._merge_critical_dates(classification, cleaned_text)

            enhanced_questions = self._enhance_questions(questions, estimate_source)

            inserted_count = chunk_state["inserted"]
            result["questions"] = enhanced_questions
            result["total_questions"] = inserted_count or len(enhanced_questions)
            if rfp_id and inserted_count:
                result["questions_persisted"] = True
                await self._backfill_question_sources(rfp_id, enhanced_questions, estimate_source)

            # Parse time tracking
            self._record_parse_time(result, rfp_id, parse_start)

            result["success"] = True
            return result

        except Exception as e:
            result["errors"].append(f"Multi-document RFP parsing error: {str(e)}")
            return result

    async def batch_parse_rfps(self, files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Parse multiple RFP documents in parallel.

        Args:
            files: List of file dictionaries with 'content', 'filename', 'rfp_id'

        Returns:
            List of parsing results
        """
        tasks = []
        for file_info in files:
            task = self.parse_rfp_document(
                file_content=file_info["content"], filename=file_info["filename"], rfp_id=file_info.get("rfp_id")
            )
            tasks.append(task)

        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Convert exceptions to error results
        final_results: List[Dict[str, Any]] = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                final_results.append({"success": False, "filename": files[i]["filename"], "errors": [str(result)]})
            else:
                final_results.append(cast(Dict[str, Any], result))

        return final_results


rfp_parser_service = RFPParserService()
