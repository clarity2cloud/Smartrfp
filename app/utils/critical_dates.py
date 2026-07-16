"""
Critical date extraction + normalization utilities.

Goal: reliably extract key procurement dates from noisy RFP text and normalize
them into ISO strings for downstream UI + exports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from dateutil import parser as date_parser

_DATE_KEYS: Tuple[str, ...] = (
    "submission_deadline",
    "bid_opening",
    "pre_bid_meeting",
    "project_start",
    "project_end",
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def _looks_numeric_date(text: str) -> bool:
    return bool(re.search(r"\b\d{1,2}\s*[-/\.]\s*\d{1,2}\s*[-/\.]\s*\d{2,4}\b", text))


def parse_date_to_iso(value: Any) -> str:
    """
    Parse a date-ish string into ISO8601 (or YYYY-MM-DD where time is absent).
    Returns empty string when parsing fails.
    """
    raw = _clean(value)
    if not raw:
        return ""

    # Remove trailing punctuation / bullets that often break fuzzy parsing.
    raw = re.sub(r"•+", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()

    # Quick reject for values like "Not found" / "N/A".
    lowered = raw.lower()
    if lowered in {"not found", "na", "n/a", "none", "null", "-"}:
        return ""

    # Heuristic: India/most RFPs use DD/MM/YYYY more than MM/DD/YYYY.
    # If it looks numeric, bias dayfirst=True; otherwise let dateutil infer.
    dayfirst = _looks_numeric_date(raw)

    try:
        dt = date_parser.parse(raw, fuzzy=True, dayfirst=dayfirst)
    except Exception:
        # Retry with flipped dayfirst for ambiguous numeric formats.
        try:
            dt = date_parser.parse(raw, fuzzy=True, dayfirst=not dayfirst)
        except Exception:
            return ""

    # If dateutil returned a naive datetime, keep it naive (no timezone guessing).
    # Normalise to second precision to avoid noisy microseconds in storage.
    dt = dt.replace(microsecond=0)

    # Prefer date-only ISO when no time was present in the source string.
    if not re.search(r"\b\d{1,2}:\d{2}\b", raw) and not re.search(r"\b(am|pm)\b", raw, re.I):
        return dt.date().isoformat()
    return dt.isoformat()


def normalize_critical_dates(dates: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """
    Normalize/parse any dict of critical dates into stable keys with ISO values.
    Unknown keys are ignored. Missing keys become "".
    """
    source = dates or {}
    normalized: Dict[str, str] = dict.fromkeys(_DATE_KEYS, "")
    if not isinstance(source, dict):
        return normalized

    for key in _DATE_KEYS:
        normalized[key] = parse_date_to_iso(source.get(key))
    return normalized


@dataclass(frozen=True)
class _Pattern:
    field: str
    regex: "re.Pattern[str]"


def _compile_patterns() -> List[_Pattern]:
    # Patterns match a *line* that contains the label and then a date.
    # Keep them conservative to avoid grabbing unrelated dates.
    date_snippet = (
        r"(?P<date>"
        r"(?:\d{1,2}\s*[-/\.]\s*\d{1,2}\s*[-/\.]\s*\d{2,4})"
        r"|(?:\d{4}\s*[-/\.]\s*\d{1,2}\s*[-/\.]\s*\d{1,2})"
        r"|(?:[A-Za-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+\d{2,4})"
        r"|(?:\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}[,]?\s+\d{2,4})"
        r")"
    )

    def pat(field: str, label: str) -> _Pattern:
        return _Pattern(
            field=field,
            regex=re.compile(
                rf"(?i)\b{label}\b[^\n]{{0,80}}{date_snippet}",
            ),
        )

    return [
        # Submission deadline / due date
        pat(
            "submission_deadline",
            r"(submission\s+deadline|bid\s+submission\s+deadline|last\s+date\s+of\s+submission"
            r"|due\s+date|bid\s+due\s+date|closing\s+date|tender\s+closing\s+date)",
        ),
        # Bid opening
        pat("bid_opening", r"(bid\s+opening|tender\s+opening|opening\s+date)"),
        # Pre-bid meeting
        pat(
            "pre_bid_meeting",
            r"(pre[-\s]?bid\s+meeting|pre[-\s]?bid\s+conference"
            r"|pre[-\s]?bid\s+query|pre[-\s]?bid\s+discussion)",
        ),
        # Project timeline
        pat("project_start", r"(project\s+start|start\s+date|commencement\s+date|kick[-\s]?off)"),
        pat("project_end", r"(project\s+end|end\s+date|completion\s+date|expected\s+completion)"),
    ]


_PATTERNS = _compile_patterns()


def extract_critical_dates_from_text(text: str) -> Dict[str, str]:
    """
    Extract critical dates from raw document text (best-effort).

    Strategy:
      - scan line-by-line for labeled date mentions,
      - parse the captured date snippet into ISO,
      - return stable key dict with empty strings for missing.
    """
    clean = _clean(text)
    if not clean:
        return dict.fromkeys(_DATE_KEYS, "")

    # Keep only the early pages/lines first (dates usually appear near the front),
    # but still allow scanning a reasonable body for edge cases.
    lines = clean.splitlines()
    # Prefer first ~1200 lines; append a sample of the tail for "timeline" sections.
    head = lines[:1200]
    tail = lines[-400:] if len(lines) > 2000 else []
    scan_lines = head + tail

    candidates: Dict[str, List[str]] = {k: [] for k in _DATE_KEYS}

    for line in scan_lines:
        line = line.strip()
        if not line or len(line) < 8:
            continue
        # Reduce pathological lines (tables dumped into one line).
        if len(line) > 1000:
            line = line[:1000]
        for pattern in _PATTERNS:
            match = pattern.regex.search(line)
            if not match:
                continue
            raw_date = _clean(match.group("date"))
            if raw_date:
                candidates[pattern.field].append(raw_date)

    extracted: Dict[str, str] = dict.fromkeys(_DATE_KEYS, "")
    for key in _DATE_KEYS:
        # Prefer the first successfully parsed candidate (closest to the heading).
        for raw_date in candidates.get(key) or []:
            iso = parse_date_to_iso(raw_date)
            if iso:
                extracted[key] = iso
                break

    return extracted
