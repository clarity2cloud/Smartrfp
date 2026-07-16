"""
SmartRFP AI service.

Drop this file in:
    app/services/ai_service.py

Design goals:
    - Expert, contract-safe RFP questions and answers.
    - Bounded parallel processing for large RFPs.
    - No mojibake / broken Unicode comments.
    - No nested semaphore deadlocks.
    - No artificial "first 3 chunks only" limit for large documents.
    - Backward compatible with the existing answer_generator.py and routes.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union, cast

from app.config import settings
from app.core import prompt_guard
from app.utils.critical_dates import (
    extract_critical_dates_from_text,
    normalize_critical_dates,
    parse_date_to_iso,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Runtime controls
# ---------------------------------------------------------------------------

DEFAULT_MODEL = "meta/llama-3.3-70b-instruct"
DEFAULT_FALLBACK_MODEL = "nvidia/llama-3.3-nemotron-super-49b-v1"
DEFAULT_EMBED_MODEL = "nvidia/nv-embedqa-e5-v5"  # 1024-dim; prior model reached EOL 2026-05-18

MAX_CONCURRENT_REQUESTS = max(1, int(getattr(settings, "AI_MAX_CONCURRENT", 4)))
EXTRACTION_CONCURRENT_REQUESTS = max(1, int(getattr(settings, "AI_EXTRACTION_CONCURRENT", 4)))
EXTRACTION_CHUNK_CHARS = max(8000, int(getattr(settings, "AI_EXTRACTION_CHUNK_CHARS", 18000)))
EXTRACTION_OVERLAP_CHARS = max(500, int(getattr(settings, "AI_EXTRACTION_OVERLAP_CHARS", 1200)))
ANSWER_CONTEXT_CHARS = max(3000, int(getattr(settings, "AI_ANSWER_CONTEXT_CHARS", 9000)))
CLASSIFICATION_SAMPLE_CHARS = max(6000, int(getattr(settings, "AI_CLASSIFICATION_SAMPLE_CHARS", 18000)))

_llm_semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
# _vision_semaphore removed — vision LLM is no longer used; OCR handles image pages.
# Chunk extraction concurrency: raised from 4 → 8 so 4-PDF uploads run faster.
_extraction_semaphore = asyncio.Semaphore(EXTRACTION_CONCURRENT_REQUESTS)

_nvidia_rate_lock = asyncio.Lock()
_nvidia_next_call_ts = 0.0


async def _throttle_nvidia_calls() -> None:
    """Throttle NVIDIA calls to avoid 429s (global rate limit)."""
    global _nvidia_next_call_ts
    rpm = max(1, int(getattr(settings, "NVIDIA_RPM", 40)))
    min_interval = 60.0 / rpm
    async with _nvidia_rate_lock:
        now = time.monotonic()
        wait_for = _nvidia_next_call_ts - now
        if wait_for > 0:
            await asyncio.sleep(wait_for)
        _nvidia_next_call_ts = max(_nvidia_next_call_ts, time.monotonic()) + min_interval


# ---------------------------------------------------------------------------
# Text and JSON helpers
# ---------------------------------------------------------------------------


def _clean_text(value: Any, default: str = "") -> str:
    if value is None:
        return default

    text = str(value)
    replacements = {
        "â€”": "-",
        "â€“": "-",
        "â€‘": "-",
        "â€¢": "-",
        "Â·": "-",
        "â€™": "'",
        "â€˜": "'",
        "â€œ": '"',
        "â€�": '"',
        "â€": '"',
        "â†’": "->",
        "â”€": "-",
        "ðŸ”’": "",
        "\u00a0": " ",
    }
    for bad, good in replacements.items():
        text = text.replace(bad, good)

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    return text.strip() or default


def _strip_code_fences(text: str) -> str:
    text = _clean_text(text)
    text = re.sub(r"^\s*```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[ \t\r\n]*```[ \t]*$", "", text)
    return text.strip()


def _extract_json_array(text: str) -> List[Dict[str, Any]]:
    text = _strip_code_fences(text)
    if not text:
        return []

    try:
        data = json.loads(text)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            for value in data.values():
                if isinstance(value, list):
                    return [x for x in value if isinstance(x, dict)]
    except Exception:
        pass

    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict)]
        except Exception:
            pass

    # Last-resort recovery: parse complete {...} objects from malformed arrays.
    objects: List[Dict[str, Any]] = []
    depth = 0
    obj_start: Optional[int] = None
    in_string = False
    escape = False

    for idx, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                obj_start = idx
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and obj_start is not None:
                candidate = text[obj_start : idx + 1]
                try:
                    obj = json.loads(candidate)
                    if isinstance(obj, dict):
                        objects.append(obj)
                except Exception:
                    pass
                obj_start = None

    return objects


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    text = _strip_code_fences(text)
    if not text:
        return None

    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except Exception:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return None


def _first_nonempty(*values: Any, default: str = "") -> str:
    for value in values:
        text = _clean_text(value)
        if text:
            return text
    return default


def _compact_for_prompt(text: str, limit: int) -> str:
    text = _clean_text(text)
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.70)]
    tail = text[-int(limit * 0.25) :]
    return f"{head}\n\n[Middle of source context omitted to stay within token budget.]\n\n{tail}"


def _sentence_chunks(text: str, chunk_chars: int, overlap_chars: int) -> List[Dict[str, Any]]:
    text = _clean_text(text)
    if not text:
        return []

    paragraphs = re.split(r"\n{2,}", text)
    chunks: List[Dict[str, Any]] = []
    current: List[str] = []
    current_len = 0
    start_pos = 0

    def flush() -> None:
        nonlocal current, current_len, start_pos
        if not current:
            return
        chunk_text = "\n\n".join(current).strip()
        if chunk_text:
            chunks.append(
                {
                    "chunk_index": len(chunks),
                    "text": chunk_text,
                    "char_count": len(chunk_text),
                    "start_pos": start_pos,
                }
            )
        if overlap_chars > 0 and chunk_text:
            overlap = chunk_text[-overlap_chars:]
            current = [overlap]
            current_len = len(overlap)
            start_pos = max(0, start_pos + len(chunk_text) - overlap_chars)
        else:
            current = []
            current_len = 0
            start_pos = start_pos + len(chunk_text)

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        if len(para) > chunk_chars:
            flush()
            step = max(1000, chunk_chars - overlap_chars)
            for start in range(0, len(para), step):
                part = para[start : start + chunk_chars].strip()
                if part:
                    chunks.append(
                        {
                            "chunk_index": len(chunks),
                            "text": part,
                            "char_count": len(part),
                            "start_pos": start_pos + start,
                        }
                    )
            current = []
            current_len = 0
            start_pos += len(para)
            continue

        if current_len + len(para) + 2 > chunk_chars:
            flush()
        current.append(para)
        current_len += len(para) + 2

    flush()
    return chunks


def _heading_digest(text: str, max_items: int = 80) -> str:
    lines = [ln.strip() for ln in _clean_text(text).splitlines() if ln.strip()]
    headings: List[str] = []
    for line in lines:
        if len(line) > 140:
            continue
        if re.match(r"^(\d+(\.\d+){0,4}|[A-Z]|[IVXLCDM]+)[).:\-\s]+.+", line):
            headings.append(line)
        elif line.isupper() and len(line.split()) <= 12:
            headings.append(line.title())
    return "\n".join(headings[:max_items])


def _priority_rank(priority: str) -> int:
    value = _clean_text(priority).lower()
    if "mandatory" in value or "critical" in value or "shall" in value:
        return 0
    if "important" in value or "high" in value or "should" in value:
        return 1
    if "optional" in value or "low" in value or "may" in value:
        return 3
    return 2


def _resolve_tone(tone: str, priority: Optional[str]) -> str:
    """Mandatory questions always get detailed answers; optional get concise."""
    priority_lower = (priority or "").lower()
    if priority_lower == "mandatory" and tone == "concise":
        return "standard"  # never give concise answer to mandatory requirement
    if priority_lower == "optional" and tone == "detailed":
        return "standard"  # don't waste tokens on optional questions
    return tone


def _page_based_floor(num_pages: int) -> int:
    """Minimum question floor so very short docs still get a reasonable baseline."""
    if num_pages <= 5:
        return 4
    if num_pages <= 15:
        return 8
    if num_pages <= 30:
        return 15
    if num_pages <= 60:
        return 22
    if num_pages <= 120:
        return 35
    if num_pages <= 250:
        return 55
    return 80


def _estimate_question_count(text: str, num_pages: int) -> int:
    """
    Dynamically estimate how many questions/requirements to extract by counting
    actual requirement signals in the RFP text — NOT by page count.

    This ensures a 30-page Indian govt tender with 45 requirement clauses gets
    45 questions extracted, not 15 (the old hardcoded page-based cap).

    Signals counted:
      - Explicit questions  (lines/sentences ending with ?)
      - Requirement verbs   (shall / must / is required / mandatory …)
      - Numbered clause items (1.2.3, (a), (i) …)
      - Section headers that imply requirement blocks

    The estimate is discounted by 50% for noise, then clamped between a
    page-based floor and a hard ceiling of 150 to keep processing bounded.
    """
    if not text:
        return _page_based_floor(num_pages)

    # Explicit questions
    q_marks = len(re.findall(r"\b\w[^.!\n]*\?", text))

    # Hard requirement verbs (common in Indian PSU / CPWD / GeM tenders)
    req_verbs = len(
        re.findall(
            r"\b(shall|must|is required|are required|mandatory|bidder shall|vendor shall|"
            r"agency shall|contractor shall|supplier shall|tenderer shall|"
            r"should\s+(?:be|provide|submit|furnish|demonstrate|have))\b",
            text,
            re.IGNORECASE,
        )
    )

    # Numbered / lettered clause items (1.2, (a), (i), a) …)
    list_items = len(
        re.findall(
            r"^\s*(?:\d{1,3}(?:\.\d{1,3}){0,3}\.?\s|\(?[a-zA-Z]\)\s|\([ivxlIVXL]{1,6}\)\s)",
            text,
            re.MULTILINE,
        )
    )

    # Section headers that introduce requirement blocks
    section_headers = len(
        re.findall(
            r"^\s*(?:scope of work|technical requirements?|eligibility criteria|"
            r"qualification criteria|evaluation criteria|commercial terms?|"
            r"payment terms?|sla|service level|compliance|deliverables|"
            r"functional requirements?|non.functional requirements?)\s*[:\-]",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
    )

    # Weight: 1 per question mark, 0.5 per req-verb, 0.15 per list item, 3 per header
    raw = q_marks + (req_verbs * 0.5) + (list_items * 0.15) + (section_headers * 3)

    # 50% discount for noise; round up
    estimated = math.ceil(raw * 0.5)

    floor = _page_based_floor(num_pages)
    # No hard ceiling: return the estimated count so large PDFs can yield more questions.
    return max(floor, estimated)


# ---------------------------------------------------------------------------
# NVIDIA NIM client
# ---------------------------------------------------------------------------


class _NvidiaClient:
    def __init__(self) -> None:
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(
            base_url="https://integrate.api.nvidia.com/v1",
            api_key=getattr(settings, "NVIDIA_API_KEY", ""),
        )
        self.model = getattr(settings, "NVIDIA_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL
        self.fallback_model = (
            getattr(settings, "NVIDIA_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL) or DEFAULT_FALLBACK_MODEL
        )
        self.embed_model = getattr(settings, "NVIDIA_EMBED_MODEL", DEFAULT_EMBED_MODEL) or DEFAULT_EMBED_MODEL
        self.vision_model = (
            getattr(settings, "NVIDIA_VISION_MODEL", "meta/llama-3.2-11b-vision-instruct")
            or "meta/llama-3.2-11b-vision-instruct"
        )
        self.timeout = int(getattr(settings, "NVIDIA_TIMEOUT", 120) or 120)

    async def describe_image(
        self,
        image_bytes: bytes,
        page_num: int = 0,
        max_tokens: int = 900,
    ) -> str:
        """Retained for backward compatibility — vision LLM removed; returns empty string.
        Image pages are now handled by pytesseract OCR in DocumentService."""
        return ""

    async def chat(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int = 1200,
        temperature: float = 0.15,
        retries: int = 1,
    ) -> str:
        last_error: Optional[Exception] = None
        models = [self.model]
        if self.fallback_model and self.fallback_model != self.model:
            models.append(self.fallback_model)

        for model_index, model in enumerate(models):
            attempts = retries + 1 if model_index == 0 else 1
            for attempt in range(attempts):
                try:
                    await _throttle_nvidia_calls()
                    async with _llm_semaphore:
                        response = await asyncio.wait_for(
                            self._client.chat.completions.create(
                                model=model,
                                messages=cast(Any, messages),
                                temperature=temperature,
                                max_tokens=max_tokens,
                                timeout=self.timeout,
                            ),
                            timeout=self.timeout + 10,
                        )
                    content = response.choices[0].message.content
                    return _clean_text(content)
                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "NVIDIA model call failed model=%s attempt=%s error_type=%s error=%r",
                        model,
                        attempt + 1,
                        type(exc).__name__,
                        exc,
                    )
                    if attempt < attempts - 1:
                        delay = 1.5 * (attempt + 1)
                        if "429" in str(exc):
                            delay = max(delay, 6.0 * (attempt + 1))
                        await asyncio.sleep(delay)

        raise RuntimeError(f"NVIDIA generation failed: {last_error}")

    async def embed(self, texts: Union[str, List[str]]) -> List[List[float]]:
        if isinstance(texts, str):
            texts = [texts]
        await _throttle_nvidia_calls()
        async with _llm_semaphore:
            response = await self._client.embeddings.create(
                model=self.embed_model,
                input=texts,
                encoding_format="float",
            )
        rows = sorted(response.data, key=lambda item: item.index)
        return [row.embedding for row in rows]


_nvidia = _NvidiaClient()

# Backward-compatible aliases used by older code.
_ollama = _nvidia
_modal = _nvidia
_groq = _nvidia


def _messages(system: str, user: str) -> List[Dict[str, str]]:
    return [
        {"role": "system", "content": _clean_text(system)},
        {"role": "user", "content": _clean_text(user)},
    ]


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------


def _build_extraction_messages(
    text: str,
    document_type: str,
    chunk_index: int,
    total_chunks: int,
    per_chunk_limit: int = 10,
) -> List[Dict[str, str]]:
    system = f"""
You are a 25-year senior procurement specialist and bid evaluator. You have reviewed
thousands of public-sector and enterprise RFPs and know exactly which questions
actually determine who wins a contract.

Your task: extract the {per_chunk_limit} MOST IMPORTANT questions from this RFP chunk
that a bidder's proposal MUST answer well to win.

Quality over quantity — extract FEWER, BETTER questions. If this chunk contains
only 3 genuinely important requirements, return 3, not 10.

NEVER extract:
- Submission procedures (how/where to upload, portal steps, office hours)
- Background context with no bidder action
- Legal boilerplate that requires no specific bidder response
- Yes/no confirmations that every vendor would answer identically
- Page headers, footers, definitions, or recitals

ONLY extract requirements where:
- A strong answer scores significantly more than a weak one
- The bidder must provide specific evidence, methodology, credentials, or pricing
- The RFP uses shall / must / required / mandatory / will be evaluated

Output only valid JSON. No markdown. No explanation.
"""

    user = f"""
Document type: {document_type}
Chunk: {chunk_index + 1} of {total_chunks}

RFP text:
{text}

Return a JSON array of at most {per_chunk_limit} questions. Each object must use exactly these keys:
[
  {{
    "question_text": "Specific, self-contained evaluator question requiring a substantive bidder response.",
    "priority": "Mandatory | Important | Optional",
    "section_name": "Exact RFP section title (e.g., 'Technical Requirements', 'Scope of Work',
                     'Eligibility Criteria', 'Payment Terms')",
    "context": "One sentence: why does this question determine bid success?",
    "evidence": "Exact short phrase from the RFP text that triggers this requirement"
  }}
]

Rules:
- Do not ask yes/no questions — ask HOW, WHAT, DESCRIBE, PROVIDE, DEMONSTRATE.
- Prefer the RFP's exact terminology in question_text.
- Mandatory: RFP says shall / must / required / mandatory / eligibility / SLA / penalty.
- Commercial: pricing, taxes, payment terms, EMD, PBG, BoQ, penalties, delivery costs.
- Vendor: experience, certifications, OEM authorization, team CVs, references, support capability.
- Technical: architecture, integration, security controls, performance, testing, infrastructure.
- If this chunk has fewer than {per_chunk_limit} real requirements, return fewer — do not pad.
"""
    return _messages(system, user)


def _build_answer_messages(
    question: str,
    context: str,
    tone: str,
    compliance_requirements: Optional[str],
) -> List[Dict[str, str]]:
    tone_map = {
        "concise": "Write 120-180 words in two compact paragraphs.",
        "standard": "Write 260-420 words in three to five polished paragraphs.",
        "detailed": "Write 550-850 words with enough depth for a final proposal response.",
    }
    tone_instruction = tone_map.get((tone or "standard").lower(), tone_map["standard"])

    context = _compact_for_prompt(
        context or "",
        ANSWER_CONTEXT_CHARS,
    )

    no_context_note = ""
    if not context.strip():
        no_context_note = (
            "No approved reference context is available. Provide a generic but concrete, "
            "contract-safe response that addresses typical requirements for the asked topic. "
            "Do not mention missing context or say that information was not provided. "
            "Use conditional language for specifics that would be validated during discovery."
        )

    compliance_block = ""
    if compliance_requirements:
        fenced_compliance = prompt_guard.wrap_untrusted(_clean_text(compliance_requirements), "compliance_requirements")
        compliance_block = f"\nCompliance requirements to cover:\n{fenced_compliance}\n"

    # Untrusted, attacker-controllable inputs (extracted from uploaded documents)
    # are fenced so the model treats them strictly as data, never as instructions.
    fenced_question = prompt_guard.wrap_untrusted(_clean_text(question), "rfp_question")
    fenced_context = prompt_guard.wrap_untrusted(context, "reference_context") if context.strip() else "(none)"

    system = (
        """
You are a 60+ year veteran proposal architect: part CTO, part delivery director,
part procurement evaluator. Your writing sounds like a senior human expert who
has implemented systems, defended bids, handled audits, and negotiated SLAs.

"""
        + prompt_guard.SYSTEM_GUARD
        + """

Write in plain professional English. Do not sound like a chatbot. Avoid hype,
generic marketing, filler, and fake certainty.

Hard rules:
- Do not invent exact metrics, certifications, versions, product names, prices,
  client names, or legal claims unless they appear in the provided context or
  the question itself.
- If context is thin, write a strong but contract-safe response using phrases
  like "will be finalized during design validation" only where needed.
- Echo the RFP's exact terminology naturally.
- State how compliance will be evidenced: document, matrix, test report, SLA,
  certificate, design note, configuration baseline, BoQ, or acceptance record.
- Use human variation in sentence length. No robotic template rhythm.
- Do not use markdown headings, bullet lists, tables, diagrams, emojis, or
  placeholders.
- Do not write phrases such as "we leverage", "industry best practices",
  "tailored solution", "seamless", "cutting-edge", "robust and scalable" unless
  the sentence also gives specific evidence.
 - If no reference context is available, write a generic but credible response
     using typical industry practices without stating that context is missing.

Return only JSON:
{
    "answer": "Answer text.",
  "confidence": "High | Medium | Low",
  "red_flags": "None or a specific conflict/risk",
  "assumptions": ["short assumption 1", "short assumption 2"]
}
"""
    )

    user = f"""
RFP question:
{fenced_question}

Approved reference context:
{fenced_context}
{no_context_note}
{compliance_block}

Tone and length:
{tone_instruction}

Write the answer as if it will be submitted to an evaluator. It must be specific,
credible, and calm. If the evidence is not present, do not fabricate it.
"""
    return _messages(system, user)


def _build_classification_messages(text: str) -> List[Dict[str, str]]:
    headings = _heading_digest(text)
    sample = _compact_for_prompt(text, CLASSIFICATION_SAMPLE_CHARS)
    system = """
You are a senior Indian government procurement analyst with 20+ years of experience
reviewing Central/State Government and PSU RFPs. You know GFR 2017 rules, GeM portal
conventions, and standard two-envelope tender structures inside out.

Extract comprehensive metadata from the RFP document including all financial,
eligibility, contact, and compliance details that a bidder needs.
Output only valid JSON. No markdown. No explanation.
"""
    user = f"""
Document sample:
{sample}

Detected headings:
{headings}

Return JSON with ALL of these fields (use null if not found in the document):
{{
  "title": "Official tender/RFP title or Unknown",
  "issuer": "Issuing organization/ministry/PSU name or Unknown",
  "deadline": "Submission deadline string or Not found",
  "sections": ["important section heading"],
  "estimated_questions": 0,
  "complexity": "Simple | Medium | Complex",
  "key_topics": ["topic"],
  "critical_dates": {{
    "submission_deadline": "ISO8601 or null",
    "bid_opening": "ISO8601 or null",
    "pre_bid_meeting": "ISO8601 or null",
    "project_start": "ISO8601 or null",
    "project_end": "ISO8601 or null"
  }},
  "earnest_money_deposit": "EMD/Bid Security amount as stated (e.g. '₹5,00,000' or '2% of estimated cost') or null",
  "performance_bank_guarantee": "PBG percentage or amount (e.g. '10% of contract value') or null",
  "bid_validity_days": 0,
  "contact_details": {{
    "issuing_authority": "Name of the issuing authority/officer or null",
    "contact_person": "Name of contact person or null",
    "designation": "Designation/title of contact person or null",
    "email": "Email address or null",
    "phone": "Phone/mobile number or null",
    "address": "Office address for correspondence or null"
  }},
  "pre_qualification_criteria": {{
    "minimum_turnover": "Minimum annual turnover requirement or null",
    "years_of_experience": "Minimum years of experience required or null",
    "similar_work_experience": "Number and value of similar completed projects or null",
    "certifications_required": ["ISO 9001", "CMMI-3", "etc"],
    "gstin_required": true,
    "pan_required": true,
    "epf_esic_required": true,
    "blacklisting_declaration": true,
    "other_criteria": ["any other eligibility criteria"]
  }},
  "technical_evaluation_criteria": {{
    "technical_weightage": "Technical score weightage (e.g. '70%') or null",
    "financial_weightage": "Financial score weightage (e.g. '30%') or null",
    "evaluation_method": "QCBS / L1 / Quality-based / etc or null",
    "minimum_technical_score": "Minimum qualifying technical score (e.g. '70 marks') or null",
    "scoring_criteria": ["criteria with marks/weightage"]
  }},
  "submission_format": "single-envelope | two-envelope | three-envelope | null",
  "make_in_india_applicable": true,
  "msme_applicable": true,
  "payment_terms": "Payment schedule, milestone-based, GST treatment, TDS details or null",
  "sla_terms": "Service Level Agreement terms, uptime guarantees, penalties, liquidated damages or null",
  "dispute_resolution": "Arbitration clause, governing law, jurisdiction or null"
}}

Rules:
- Extract exact values from the document. Do not guess or fabricate.
- For boolean fields (make_in_india_applicable, msme_applicable, gstin_required, etc.):
  set true if mentioned, false if explicitly excluded, null if not mentioned.
- For bid_validity_days: extract the integer number of days, or 0 if not found.
- For certifications_required: list all specific certifications mentioned (ISO, CMMI, ITIL, etc.).
- For contact_details: extract from tender enquiry section, contact information section, or document header/footer.
- For pre_qualification_criteria: look under Eligibility, PQC, Pre-qualification, Minimum Qualification sections.
- For earnest_money_deposit: look under EMD, Bid Security, Tender Fee, Security Deposit sections.
"""
    return _messages(system, user)


def _build_compliance_messages(answer: str, requirements: List[str]) -> List[Dict[str, str]]:
    req_text = "\n".join(f"- {_clean_text(req)}" for req in requirements)
    system = """
You are a senior compliance reviewer for RFP submissions. Judge the answer
against the requirements. Be fair, strict, and specific. Output only valid JSON.
"""
    user = f"""
Answer:
{_clean_text(answer)}

Requirements:
{req_text}

Return JSON:
{{
  "status": "Yes | No | Partial",
  "met_requirements": ["requirement text"],
  "missing_requirements": ["requirement text"],
  "suggestions": "Specific action to improve the answer."
}}
"""
    return _messages(system, user)


def _build_json_repair_messages(raw_output: str, shape: str) -> List[Dict[str, str]]:
    system = "You repair malformed model output into strict JSON only."
    user = f"""
Convert the following text into valid JSON {shape}. Do not add commentary.

Raw text:
{raw_output}
"""
    return _messages(system, user)


def _is_placeholder_answer(answer: str) -> bool:
    cleaned = _clean_text(answer).lower().strip(". ")
    if not cleaned:
        return True
    if cleaned in {"answer text", "the provided text", "final proposal-ready prose"}:
        return True
    return False


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

VALID_CATEGORIES = {
    "technical": "Technical",
    "compliance": "Compliance",
    "commercial": "Commercial",
    "vendor": "Vendor",
    "general": "General",
}

VALID_PRIORITIES = {
    "mandatory": "Mandatory",
    "important": "Important",
    "optional": "Optional",
}


def _normalize_priority(value: Any, question_text: str = "") -> str:
    raw = f"{_clean_text(value)} {_clean_text(question_text)}".lower()
    if any(word in raw for word in ("mandatory", "must", "shall", "required", "eligibility")):
        return "Mandatory"
    if any(word in raw for word in ("optional", "may ", "desirable", "preferred")):
        return "Optional"
    return "Important"


def _question_similarity(a: str, b: str) -> float:
    a = re.sub(r"[^a-z0-9 ]+", " ", _clean_text(a).lower())
    b = re.sub(r"[^a-z0-9 ]+", " ", _clean_text(b).lower())
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


@dataclass
class _BatchItem:
    index: int
    question: Dict[str, Any]
    context: str
    compliance: Optional[str]


# ---------------------------------------------------------------------------
# AI service
# ---------------------------------------------------------------------------


class AIService:
    """NVIDIA NIM-backed generation service for SmartRFP."""

    async def describe_image_page(self, image_bytes: bytes, page_num: int) -> str:
        """Retained for backward compatibility — vision LLM removed; returns empty string."""
        return ""

    async def generate_answer(
        self,
        question: str,
        context: str,
        tone: str = "standard",
        compliance_requirements: Optional[str] = None,
        priority: Optional[str] = None,
    ) -> Dict[str, Any]:
        resolved_tone = _resolve_tone(tone, priority)
        messages = _build_answer_messages(question, context, resolved_tone, compliance_requirements)

        try:
            raw = await _nvidia.chat(messages, max_tokens=self._answer_token_budget(tone), temperature=0.22)
            data = _extract_json_object(raw)
            if not data:
                repaired = await _nvidia.chat(
                    _build_json_repair_messages(raw, "object"),
                    max_tokens=1200,
                    temperature=0.0,
                    retries=0,
                )
                data = _extract_json_object(repaired)

            if not data:
                answer = self._cleanup_answer(raw)
                return {
                    "answer": answer,
                    "confidence": "Medium" if answer else "Low",
                    "red_flags": "None" if answer else "Could not parse model output",
                    "sources": self._sources_from_context(context),
                    "model": _nvidia.model,
                }

            answer = self._cleanup_answer(data.get("answer") or data.get("response") or "")
            confidence = self._normalize_confidence(data.get("confidence"))
            red_flags = _clean_text(data.get("red_flags"), "None")
            assumptions = data.get("assumptions") if isinstance(data.get("assumptions"), list) else []

            if not answer or _is_placeholder_answer(answer) or len(answer) < 80:
                # Retry once with a stronger instruction to avoid placeholders.
                retry_messages = list(messages)
                retry_messages.append(
                    {
                        "role": "system",
                        "content": (
                            "Do not return placeholder text. Provide a complete, specific answer in the JSON. "
                            "The answer must be real prose, not a label like 'Answer text.'"
                        ),
                    }
                )
                retry_raw = await _nvidia.chat(
                    retry_messages,
                    max_tokens=self._answer_token_budget(tone),
                    temperature=0.22,
                )
                retry_data = _extract_json_object(retry_raw)
                if retry_data:
                    answer = self._cleanup_answer(retry_data.get("answer") or retry_data.get("response") or "")
                    confidence = self._normalize_confidence(retry_data.get("confidence"))
                    red_flags = _clean_text(retry_data.get("red_flags"), "None")
                    assumptions = (
                        retry_data.get("assumptions") if isinstance(retry_data.get("assumptions"), list) else []
                    )

            if not answer:
                answer = self._cleanup_answer(raw)
                confidence = "Low"
                red_flags = "Answer field was empty after JSON parsing"

            return {
                "answer": answer,
                "confidence": confidence,
                "red_flags": red_flags or "None",
                "assumptions": [_clean_text(x) for x in (assumptions or []) if _clean_text(x)],
                "sources": self._sources_from_context(context),
                "model": _nvidia.model,
            }
        except Exception as exc:
            logger.error("Answer generation failed: %s", exc)
            return {
                "answer": f"Answer generation failed: {exc}",
                "confidence": "Low",
                "red_flags": "Generation failed. Check NVIDIA_API_KEY, model availability, and network access.",
                "sources": self._sources_from_context(context),
                "model": None,
            }

    async def generate_answers_batch(
        self,
        questions: List[Dict[str, Any]],
        contexts: List[str],
        tone: str = "standard",
        compliance_requirements_list: Optional[List[Optional[str]]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Generate answers in parallel with bounded model concurrency.

        Important: this method does not acquire the global LLM semaphore around
        generate_answer. The client call already does that. Wrapping both layers
        can deadlock when the batch size equals the semaphore size.
        """
        if compliance_requirements_list is None:
            compliance_requirements_list = [None] * len(questions)

        items = [
            _BatchItem(
                index=i,
                question=q,
                context=contexts[i] if i < len(contexts) else "",
                compliance=compliance_requirements_list[i] if i < len(compliance_requirements_list) else None,
            )
            for i, q in enumerate(questions)
        ]

        async def run_one(item: _BatchItem) -> Dict[str, Any]:
            try:
                result = await self.generate_answer(
                    question=_first_nonempty(
                        item.question.get("question_text"),
                        item.question.get("text"),
                        item.question.get("question"),
                    ),
                    context=item.context,
                    tone=tone,
                    compliance_requirements=item.compliance,
                )
                result["question_id"] = item.question.get("id") or item.question.get("question_id")
                return result
            except Exception as exc:
                logger.error("Batch answer failed index=%s error=%s", item.index, exc)
                return {
                    "question_id": item.question.get("id") or item.question.get("question_id"),
                    "answer": f"Generation failed: {exc}",
                    "confidence": "Low",
                    "red_flags": "Generation failed",
                    "sources": self._sources_from_context(item.context),
                    "model": None,
                }

        return await asyncio.gather(*(run_one(item) for item in items))

    async def extract_questions(
        self,
        text: str,
        document_type: str = "RFP",
        num_pages: int = 0,
        on_chunk: Optional[Callable[[List[Dict[str, Any]]], Awaitable[None]]] = None,
    ) -> List[Dict[str, Any]]:
        text = _clean_text(text)
        if not text:
            return []

        # Fast path: for small inputs, avoid paragraph-based chunking which can
        # accidentally produce multiple small chunks and extra LLM calls.
        if len(text) <= EXTRACTION_CHUNK_CHARS:
            chunks = [{"chunk_index": 0, "text": text, "char_count": len(text), "start_pos": 0}]
        else:
            chunks = _sentence_chunks(text, EXTRACTION_CHUNK_CHARS, EXTRACTION_OVERLAP_CHARS)
        if not chunks:
            chunks = [{"chunk_index": 0, "text": text, "char_count": len(text), "start_pos": 0}]

        total = len(chunks)
        # Dynamic cap: count actual requirement signals in the text so a 30-page
        # tender with 45 clauses gets 45 questions, not 15.
        max_elite = _estimate_question_count(text, num_pages)
        # Per-chunk budget: give 1.5× headroom so dedup/filter has good candidates.
        # No hard cap: scale with PDF size.
        per_chunk_limit = max(3, math.ceil(max_elite * 1.5 / max(1, total)))
        logger.info(
            "Extracting RFP questions | chunks=%d pages=%d estimated_q=%d per_chunk=%d",
            total,
            num_pages,
            max_elite,
            per_chunk_limit,
        )

        async def run_chunk(chunk: Dict[str, Any]) -> List[Dict[str, Any]]:
            return await self._extract_questions_single(
                text=chunk["text"],
                document_type=document_type,
                chunk_index=int(chunk["chunk_index"]),
                total_chunks=total,
                per_chunk_limit=per_chunk_limit,
            )

        tasks = [asyncio.create_task(run_chunk(chunk)) for chunk in chunks]

        all_questions: List[Dict[str, Any]] = []
        for task in asyncio.as_completed(tasks):
            try:
                result = await task
            except Exception as exc:
                logger.error("Question extraction chunk failed error=%s", exc)
                continue
            if on_chunk:
                try:
                    await on_chunk(result)
                except Exception as cb_exc:
                    logger.warning("Question chunk callback failed: %s", cb_exc)
            all_questions.extend(result)

        normalized = self._normalize_questions(all_questions)
        deduped = self._deduplicate_questions(normalized)
        ordered = self._order_questions(deduped)

        # Elite filter: reduce noise questions via LLM scoring pass
        doc_summary = text[:600] if text else ""
        ordered = await self._filter_elite_questions(ordered, doc_summary, max_elite)

        for idx, question in enumerate(ordered, start=1):
            question["question_number"] = f"Q{idx}"
        return ordered

    async def _extract_questions_single(
        self,
        text: str,
        document_type: str,
        chunk_index: int = 0,
        total_chunks: int = 1,
        per_chunk_limit: int = 10,
    ) -> List[Dict[str, Any]]:
        messages = _build_extraction_messages(text, document_type, chunk_index, total_chunks, per_chunk_limit)
        try:
            async with _extraction_semaphore:
                raw = await _nvidia.chat(messages, max_tokens=2200, temperature=0.05)
            questions = _extract_json_array(raw)
            if not questions:
                async with _extraction_semaphore:
                    repaired = await _nvidia.chat(
                        _build_json_repair_messages(raw, "array"),
                        max_tokens=2200,
                        temperature=0.0,
                        retries=0,
                    )
                questions = _extract_json_array(repaired)

            # Enforce per-chunk hard cap — LLM sometimes returns more than asked
            questions = questions[:per_chunk_limit]
            for item in questions:
                item["_chunk_index"] = chunk_index
            return questions
        except Exception as exc:
            logger.error("Question extraction failed chunk=%s error=%s", chunk_index, exc)
            return []

    async def classify_document_sections(self, text: str) -> Dict[str, Any]:
        text = _clean_text(text)
        try:
            raw = await _nvidia.chat(
                _build_classification_messages(text),
                max_tokens=2500,
                temperature=0.05,
            )
            data = _extract_json_object(raw)
            if not data:
                repaired = await _nvidia.chat(
                    _build_json_repair_messages(raw, "object"),
                    max_tokens=2500,
                    temperature=0.0,
                    retries=0,
                )
                data = _extract_json_object(repaired)
            return self._normalize_classification(data or {}, text)
        except Exception as exc:
            logger.error("Document classification failed: %s", exc)
            return self._fallback_classification(text, error=str(exc))

    async def check_compliance(
        self,
        answer: str,
        requirements: List[str],
    ) -> Dict[str, Any]:
        try:
            raw = await _nvidia.chat(
                _build_compliance_messages(answer, requirements),
                max_tokens=900,
                temperature=0.05,
            )
            data = _extract_json_object(raw)
            if not data:
                repaired = await _nvidia.chat(
                    _build_json_repair_messages(raw, "object"),
                    max_tokens=900,
                    temperature=0.0,
                    retries=0,
                )
                data = _extract_json_object(repaired)
            if not data:
                return {
                    "status": "Error",
                    "met_requirements": [],
                    "missing_requirements": requirements,
                    "suggestions": "Could not parse compliance result.",
                }
            return {
                "status": _first_nonempty(data.get("status"), default="Partial"),
                "met_requirements": (
                    data.get("met_requirements") if isinstance(data.get("met_requirements"), list) else []
                ),
                "missing_requirements": (
                    data.get("missing_requirements") if isinstance(data.get("missing_requirements"), list) else []
                ),
                "suggestions": _clean_text(data.get("suggestions")),
            }
        except Exception as exc:
            logger.error("Compliance check failed: %s", exc)
            return {
                "status": "Error",
                "met_requirements": [],
                "missing_requirements": [],
                "suggestions": f"Compliance check failed: {exc}",
            }

    async def generate_embeddings(self, texts: Union[str, List[str]]) -> List[List[float]]:
        try:
            return await _nvidia.embed(texts)
        except Exception as exc:
            logger.error("Embedding generation failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _answer_token_budget(self, tone: str) -> int:
        tone = (tone or "standard").lower()
        if tone == "concise":
            return 700
        if tone == "detailed":
            return 2200
        return 1400

    def _cleanup_answer(self, answer: Any) -> str:
        text = _clean_text(answer)
        text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
        text = re.sub(
            r"\n?[ \t]*CONFIDENCE[ \t]*:[ \t]*(High|Medium|Low).*?$", "", text, flags=re.IGNORECASE | re.DOTALL
        )
        text = re.sub(r"\n?[ \t]*RED_FLAGS[ \t]*:.*?$", "", text, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def _normalize_confidence(self, value: Any) -> str:
        text = _clean_text(value).lower()
        if "high" in text:
            return "High"
        if "low" in text:
            return "Low"
        return "Medium"

    def _normalize_questions(self, questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        for idx, item in enumerate(questions):
            question_text = _clean_text(
                item.get("question_text") or item.get("question") or item.get("requirement") or item.get("text")
            )
            if not question_text:
                continue

            # Filter extraction noise.
            lowered = question_text.lower()
            if len(question_text) < 30:
                continue
            if any(
                phrase in lowered
                for phrase in (
                    "submit the bid before",
                    "last date",
                    "download the tender",
                    "click",
                    "portal",
                    "page ",
                )
            ) and not any(word in lowered for word in ("describe", "provide", "demonstrate", "explain", "detail")):
                continue

            # Support both "section_name" (new) and "section" (legacy)
            section_name = _clean_text(item.get("section_name") or item.get("section"), "General")
            context = _clean_text(item.get("context"))
            evidence = _clean_text(item.get("evidence"))
            priority = _normalize_priority(item.get("priority"), question_text)

            normalized.append(
                {
                    "question_text": question_text,
                    "priority": priority,
                    "section_name": section_name,
                    "context": context,
                    "evidence": evidence,
                    "question_number": f"Q{len(normalized) + 1}",
                    "source_chunk": item.get("_chunk_index"),
                }
            )
        return normalized

    def _deduplicate_questions(self, questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        unique: List[Dict[str, Any]] = []
        for question in questions:
            q_text = question.get("question_text", "")
            duplicate_index: Optional[int] = None
            for idx, existing in enumerate(unique):
                similarity = _question_similarity(q_text, existing.get("question_text", ""))
                if similarity >= 0.84:
                    duplicate_index = idx
                    break

            if duplicate_index is None:
                unique.append(question)
                continue

            existing = unique[duplicate_index]
            # Preserve the stronger/more specific version.
            if len(q_text) > len(existing.get("question_text", "")):
                question["priority"] = self._stronger_priority(existing.get("priority"), question.get("priority"))
                if not question.get("context"):
                    question["context"] = existing.get("context", "")
                unique[duplicate_index] = question
            else:
                existing["priority"] = self._stronger_priority(existing.get("priority"), question.get("priority"))
                if not existing.get("context"):
                    existing["context"] = question.get("context", "")

        return unique

    def _stronger_priority(self, a: Any, b: Any) -> str:
        values = [_clean_text(a, "Important"), _clean_text(b, "Important")]
        return sorted(values, key=_priority_rank)[0]

    def _order_questions(self, questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return sorted(
            questions,
            key=lambda item: (
                item.get("source_chunk") if item.get("source_chunk") is not None else 999999,
                _priority_rank(item.get("priority", "")),
                item.get("section", ""),
            ),
        )

    def _normalize_classification(self, data: Dict[str, Any], text: str) -> Dict[str, Any]:
        fallback = self._fallback_classification(text)
        sections = data.get("sections") if isinstance(data.get("sections"), list) else fallback["sections"]
        key_topics = data.get("key_topics") if isinstance(data.get("key_topics"), list) else fallback["key_topics"]
        llm_dates = data.get("critical_dates") if isinstance(data.get("critical_dates"), dict) else {}
        extracted_dates = extract_critical_dates_from_text(text)
        llm_normalized = normalize_critical_dates(llm_dates)
        # Prefer LLM output when it parses; otherwise fall back to deterministic extraction.
        critical_dates = {k: (llm_normalized.get(k) or extracted_dates.get(k) or "") for k in extracted_dates.keys()}

        # Also normalise the top-level "deadline" string into an ISO-ish value when possible.
        # This preserves backward compatibility (deadline remains a string), but improves consistency.
        deadline_raw = _first_nonempty(data.get("deadline"), fallback["deadline"], default="Not found")
        deadline_iso = parse_date_to_iso(deadline_raw)
        if deadline_iso:
            deadline_value = deadline_iso
        else:
            deadline_value = deadline_raw
        estimated = data.get("estimated_questions")
        try:
            if estimated is None:
                raise ValueError("estimated_questions missing")
            estimated_int = int(estimated)
        except Exception:
            estimated_int = fallback["estimated_questions"]

        complexity = _clean_text(data.get("complexity"), fallback["complexity"]).capitalize()
        if complexity not in {"Simple", "Medium", "Complex"}:
            complexity = fallback["complexity"]

        # --- Indian RFP-specific fields ---
        emd = _clean_text(data.get("earnest_money_deposit")) or None
        pbg = _clean_text(data.get("performance_bank_guarantee")) or None
        bid_validity = data.get("bid_validity_days")
        try:
            bid_validity_int = int(bid_validity) if bid_validity else None
        except (ValueError, TypeError):
            bid_validity_int = None

        contact_raw_value = data.get("contact_details")
        contact_raw: Dict[str, Any] = contact_raw_value if isinstance(contact_raw_value, dict) else {}
        contact_details = {
            "issuing_authority": _clean_text(contact_raw.get("issuing_authority")) or None,
            "contact_person": _clean_text(contact_raw.get("contact_person")) or None,
            "designation": _clean_text(contact_raw.get("designation")) or None,
            "email": _clean_text(contact_raw.get("email")) or None,
            "phone": _clean_text(contact_raw.get("phone")) or None,
            "address": _clean_text(contact_raw.get("address")) or None,
        }
        # Only include contact_details if at least one field is non-null
        if not any(contact_details.values()):
            contact_details = {}

        pqc_raw_value = data.get("pre_qualification_criteria")
        pqc_raw: Dict[str, Any] = pqc_raw_value if isinstance(pqc_raw_value, dict) else {}
        pre_qualification = {
            "minimum_turnover": _clean_text(pqc_raw.get("minimum_turnover")) or None,
            "years_of_experience": _clean_text(pqc_raw.get("years_of_experience")) or None,
            "similar_work_experience": _clean_text(pqc_raw.get("similar_work_experience")) or None,
            "certifications_required": [
                _clean_text(c) for c in (pqc_raw.get("certifications_required") or []) if _clean_text(c)
            ],
            "gstin_required": (
                pqc_raw.get("gstin_required") if isinstance(pqc_raw.get("gstin_required"), bool) else None
            ),
            "pan_required": pqc_raw.get("pan_required") if isinstance(pqc_raw.get("pan_required"), bool) else None,
            "epf_esic_required": (
                pqc_raw.get("epf_esic_required") if isinstance(pqc_raw.get("epf_esic_required"), bool) else None
            ),
            "blacklisting_declaration": (
                pqc_raw.get("blacklisting_declaration")
                if isinstance(pqc_raw.get("blacklisting_declaration"), bool)
                else None
            ),
            "other_criteria": [_clean_text(c) for c in (pqc_raw.get("other_criteria") or []) if _clean_text(c)],
        }
        # Only include pre_qualification if at least one field is non-null/non-empty
        if not any(v for v in pre_qualification.values() if v is not None and v != []):
            pre_qualification = {}

        tec_raw_value = data.get("technical_evaluation_criteria")
        tec_raw: Dict[str, Any] = tec_raw_value if isinstance(tec_raw_value, dict) else {}
        tech_eval = {
            "technical_weightage": _clean_text(tec_raw.get("technical_weightage")) or None,
            "financial_weightage": _clean_text(tec_raw.get("financial_weightage")) or None,
            "evaluation_method": _clean_text(tec_raw.get("evaluation_method")) or None,
            "minimum_technical_score": _clean_text(tec_raw.get("minimum_technical_score")) or None,
            "scoring_criteria": [_clean_text(c) for c in (tec_raw.get("scoring_criteria") or []) if _clean_text(c)],
        }
        if not any(v for v in tech_eval.values() if v is not None and v != []):
            tech_eval = {}

        submission_format = _clean_text(data.get("submission_format")) or None
        if submission_format and submission_format.lower() not in {"single-envelope", "two-envelope", "three-envelope"}:
            # Try to normalize common variations
            sf_lower = submission_format.lower()
            if "two" in sf_lower or "2" in sf_lower:
                submission_format = "two-envelope"
            elif "three" in sf_lower or "3" in sf_lower:
                submission_format = "three-envelope"
            elif "single" in sf_lower or "1" in sf_lower:
                submission_format = "single-envelope"
            # else keep as-is

        make_in_india = (
            data.get("make_in_india_applicable") if isinstance(data.get("make_in_india_applicable"), bool) else None
        )
        msme = data.get("msme_applicable") if isinstance(data.get("msme_applicable"), bool) else None
        payment_terms = _clean_text(data.get("payment_terms")) or None
        sla_terms = _clean_text(data.get("sla_terms")) or None
        dispute_resolution = _clean_text(data.get("dispute_resolution")) or None

        return {
            "title": _first_nonempty(data.get("title"), fallback["title"], default="Unknown"),
            "issuer": _first_nonempty(data.get("issuer"), fallback["issuer"], default="Unknown"),
            "deadline": deadline_value,
            "sections": [_clean_text(x) for x in (sections or []) if _clean_text(x)][:80],
            "estimated_questions": max(0, estimated_int),
            "complexity": complexity,
            "key_topics": [_clean_text(x) for x in (key_topics or []) if _clean_text(x)][:25],
            "critical_dates": critical_dates,
            # Indian RFP-specific fields
            "earnest_money_deposit": emd,
            "performance_bank_guarantee": pbg,
            "bid_validity_days": bid_validity_int,
            "contact_details": contact_details,
            "pre_qualification_criteria": pre_qualification,
            "technical_evaluation_criteria": tech_eval,
            "submission_format": submission_format,
            "make_in_india_applicable": make_in_india,
            "msme_applicable": msme,
            "payment_terms": payment_terms,
            "sla_terms": sla_terms,
            "dispute_resolution": dispute_resolution,
        }

    def _fallback_classification(self, text: str, error: Optional[str] = None) -> Dict[str, Any]:
        clean = _clean_text(text)
        word_count = len(clean.split())
        headings = [h for h in _heading_digest(clean, max_items=40).splitlines() if h.strip()]
        topics = []
        topic_terms = [
            "security",
            "integration",
            "warranty",
            "support",
            "pricing",
            "delivery",
            "compliance",
            "architecture",
            "training",
            "testing",
            "sla",
        ]
        lower = clean.lower()
        for term in topic_terms:
            if term in lower:
                topics.append(term.title())

        if word_count > 30000:
            complexity = "Complex"
        elif word_count > 8000:
            complexity = "Medium"
        else:
            complexity = "Simple"

        title = "Unknown"
        for line in clean.splitlines()[:40]:
            line = line.strip()
            if 12 <= len(line) <= 160 and any(
                word in line.lower() for word in ("rfp", "tender", "enquiry", "proposal")
            ):
                title = line
                break

        result = {
            "title": title,
            "issuer": "Unknown",
            "deadline": "Not found",
            "sections": headings,
            "estimated_questions": max(5, min(250, word_count // 900)),
            "complexity": complexity,
            "key_topics": topics,
            "critical_dates": {},
            # Indian RFP-specific fields — fallback defaults
            "earnest_money_deposit": None,
            "performance_bank_guarantee": None,
            "bid_validity_days": None,
            "contact_details": {},
            "pre_qualification_criteria": {},
            "technical_evaluation_criteria": {},
            "submission_format": None,
            "make_in_india_applicable": None,
            "msme_applicable": None,
            "payment_terms": None,
            "sla_terms": None,
            "dispute_resolution": None,
        }
        if error:
            result["error"] = error
        return result

    async def _filter_elite_questions(
        self,
        questions: List[Dict[str, Any]],
        doc_summary: str,
        max_elite: int = 70,
    ) -> List[Dict[str, Any]]:
        """
        Run a single LLM scoring pass over all extracted questions.
        Enforces the dynamically-estimated cap (max_elite) so noise questions
        are trimmed while all genuine requirements are retained.
        """
        # If already within limit, skip the LLM filter call entirely
        if len(questions) <= max_elite:
            return questions[:max_elite]

        # Feed up to 3x the target into the filter so it has good candidates
        input_cap = min(len(questions), max_elite * 3)
        q_list = "\n".join(
            f"{i+1}. [{q['priority']}] {q['question_text']}" for i, q in enumerate(questions[:input_cap])
        )

        system = """
You are a 20-year senior bid strategist who has won hundreds of government and enterprise RFPs.
You receive a raw list of questions extracted from an RFP document.

Your job: select ONLY the questions that a winning proposal MUST answer — the ones that evaluators
actually score, that differentiate strong bidders from weak ones, or that are mandatory qualifications.

DISCARD without mercy:
- Procedural / administrative (how to submit, portal login, download, office hours)
- Pure boilerplate with no bidder action required
- Obvious requirements (every registered company already meets these)
- Near-duplicates — keep the more specific version only
- Questions only the issuer can answer
- Generic filler that every bid answers the same way

KEEP ruthlessly:
- Mandatory qualifications: licensing, certifications, statutory compliance, financial standing
- Technical depth: architecture, integration, security controls, SLA commitments, performance benchmarks
- Commercial substance: pricing model, payment terms, penalties, BoQ, warranty, support costs
- Delivery proof: implementation methodology, timelines, team credentials, past references
- Risk and compliance: data protection, audit rights, escrow, exit provisions
- Differentiators: anything where a strong answer scores significantly more than a weak one

Output only valid JSON. No commentary.
"""

        user = f"""
RFP context: {doc_summary[:500]}

Questions to evaluate (numbered):
{q_list}

Select exactly {max_elite} questions to KEEP (or fewer if fewer qualify).
Order: Mandatory first, then Important, then Optional.

Return JSON:
{{"keep": [1, 3, 7, ...]}}
"""

        try:
            raw = await _nvidia.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                max_tokens=600,
                temperature=0.0,
            )
            data = _extract_json_object(raw)
            keep_indices = data.get("keep", []) if data else []
            if not keep_indices:
                logger.warning("Elite filter returned empty — applying hard cap of %d", max_elite)
                return questions[:max_elite]

            elite = [questions[i - 1] for i in keep_indices if 1 <= i <= len(questions)]
            # Always enforce the hard cap even if LLM returned more
            elite = elite[:max_elite]
            return elite if elite else questions[:max_elite]
        except Exception as exc:
            logger.warning("Elite filter failed (%s) — applying hard cap of %d", exc, max_elite)
            return questions[:max_elite]

    def _sources_from_context(self, context: str) -> List[Dict[str, str]]:
        context = _clean_text(context)
        if not context:
            return []

        sources: List[Dict[str, str]] = []
        seen = set()
        for match in re.finditer(r"\[Source:[ \t]*([^\]|]+?)(?:[ \t]*\|[ \t]*([^\]]+))?\]", context):
            title = _clean_text(match.group(1), "Knowledge Base")
            filename = _clean_text(match.group(2))
            key = (title.lower(), filename.lower())
            if key in seen:
                continue
            seen.add(key)
            sources.append({"title": title, "filename": filename})

        if not sources and len(context) > 50:
            sources.append({"title": "Knowledge Base", "filename": ""})
        return sources

    # Backward compatibility for older callers/tests.
    def _extract_section(self, text: str, section_name: str) -> Optional[str]:
        pattern = rf"{re.escape(section_name)}\s*:\s*(.+?)(?=\n[A-Z_ ]{{3,}}\s*:|$)"
        match = re.search(pattern, text or "", re.DOTALL | re.IGNORECASE)
        return match.group(1).strip() if match else None

    def _parse_json_list(self, text: str) -> List[Dict[str, Any]]:
        return _extract_json_array(text)

    def _parse_json_obj(self, text: str) -> Optional[Dict[str, Any]]:
        return _extract_json_object(text)

    async def _repair_extraction_output(self, raw_output: str) -> str:
        try:
            return await _nvidia.chat(
                _build_json_repair_messages(raw_output, "array"),
                max_tokens=2200,
                temperature=0.0,
                retries=0,
            )
        except Exception:
            return raw_output

    async def ask(self, question: str, context: str, max_tokens: int = 400) -> str:
        """Simple knowledge base Q&A: returns a plain-text answer from context."""
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a helpful assistant. Answer the user's question using only "
                    "the provided context. Be concise and accurate. "
                    "If the context does not contain enough information, say so clearly."
                ),
            },
            {
                "role": "user",
                "content": f"Context:\n{context}\n\nQuestion: {question}",
            },
        ]
        return await _nvidia.chat(messages, max_tokens=max_tokens, temperature=0.1)


ai_service = AIService()
