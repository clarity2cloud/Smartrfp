"""
Document text extraction service for SmartRFP.

Speed design (lightweight for low-CPU Linux):
- PyMuPDF only for PDF text extraction (fastest, lowest CPU).
- Scanned/image pages OCR'd in-process via EasyOCR (falls back to Tesseract),
  no external OCR microservice or manual model install required — model
  weights auto-download on first use (~100MB, cached under ~/.EasyOCR).
  An external OCR_SERVICE_URL can still be set to delegate to a separate
  GPU-backed service instead, but it's entirely optional.
- Vision LLM removed entirely (was 30-60s/page latency bottleneck).
- Docling removed (OOM on large PDFs).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import io
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import docx
import PyPDF2  # kept for metadata extraction only

from app.config import settings

logger = logging.getLogger(__name__)

# Process pool for CPU-bound PDF extraction. Keep this bounded in production;
# scale workers horizontally instead of letting one process consume all CPU.
_process_pool = concurrent.futures.ProcessPoolExecutor(
    max_workers=max(1, int(getattr(settings, "DOCUMENT_PROCESS_WORKERS", 2)))
)

_IMAGE_FORMATS = {"png", "jpg", "jpeg", "tiff", "tif", "bmp", "webp", "gif"}

# Pages with fewer chars than this are treated as scanned/image pages needing OCR.
IMAGE_PAGE_THRESHOLD = 60
# Max scanned pages to OCR per PDF — configurable via MAX_OCR_PAGES env var.
MAX_OCR_PAGES = int(getattr(settings, "MAX_OCR_PAGES", 30))
# External OCR service — GPU-backed, handles its own concurrency (optional; local OCR is the default).
_OCR_BATCH_SIZE = 20  # /ocr/batch API limit


# ------------------------------------------------------------------ #
# Local OCR engine (EasyOCR primary, Tesseract fallback)               #
# Lazy singleton — model weights load once per process, auto-download  #
# on first use (~100MB, cached at ~/.EasyOCR). No external service or   #
# manual install step required, mirroring the Verify-Agent approach.   #
# ------------------------------------------------------------------ #
_easyocr_reader = None
_easyocr_unavailable = False
_tesseract_available: Any = None  # tri-state: None=unchecked, True/False=cached result


def _get_easyocr_reader():
    """Lazily construct (once per process) and cache the EasyOCR reader."""
    global _easyocr_reader, _easyocr_unavailable
    if _easyocr_reader is not None or _easyocr_unavailable:
        return _easyocr_reader
    try:
        import easyocr

        _easyocr_reader = easyocr.Reader(["en"], gpu=False, verbose=False)
        logger.info("EasyOCR reader initialized (CPU, en)")
    except Exception as exc:
        logger.warning("EasyOCR unavailable, will try Tesseract fallback: %s", exc)
        _easyocr_unavailable = True
        _easyocr_reader = None
    return _easyocr_reader


def _tesseract_ready() -> bool:
    global _tesseract_available
    if _tesseract_available is not None:
        return _tesseract_available
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        _tesseract_available = True
    except Exception as exc:
        logger.warning("Tesseract unavailable: %s", exc)
        _tesseract_available = False
    return _tesseract_available


def _ocr_image_bytes(png_bytes: bytes) -> str:
    """Run local OCR on a single rendered page image. EasyOCR first, Tesseract fallback."""
    if not png_bytes:
        return ""
    try:
        import numpy as np
        from PIL import Image

        image = Image.open(io.BytesIO(png_bytes)).convert("RGB")

        reader = _get_easyocr_reader()
        if reader is not None:
            result = reader.readtext(np.array(image), detail=0, paragraph=True)
            text = "\n".join(result).strip()
            if text:
                return text

        if _tesseract_ready():
            import pytesseract

            return (pytesseract.image_to_string(image) or "").strip()
    except Exception as exc:
        logger.warning("Local OCR failed for page image: %s", exc)
    return ""


def _local_ocr_batch(page_images: List[bytes]) -> List[str]:
    """Run local OCR sequentially over rendered page images (CPU-bound, in-process)."""
    return [_ocr_image_bytes(img) for img in page_images]


class DocumentService:
    supported_formats = ["pdf", "docx", "doc", "txt"] + list(_IMAGE_FORMATS)

    async def extract_text_from_file(
        self,
        file_content: Any,
        filename: str,
        vision_callback=None,  # kept for backward compat — ignored; OCR is used instead
    ) -> Dict[str, Any]:
        """
        Extract text from a document.

        vision_callback is accepted but ignored — image pages are processed with
        pytesseract OCR, not a vision LLM. This avoids the 30-60s/page latency
        cost that made 4-PDF uploads take 3-4 minutes.
        """
        ext = Path(filename).suffix.lower().lstrip(".")
        if ext not in self.supported_formats:
            return {"success": False, "error": f"Unsupported format: {ext}", "text": "", "metadata": {}}

        try:
            if ext == "pdf":
                return await self._extract_from_pdf(file_content, filename, vision_callback)
            if ext in ("docx", "doc"):
                return await self._extract_from_docx(file_content, filename)
            if ext == "txt":
                return await self._extract_from_txt(file_content, filename)
            if ext in _IMAGE_FORMATS:
                return await self._extract_from_image(file_content, filename)
            return {"success": False, "error": f"No handler for: {ext}", "text": "", "metadata": {}}
        except Exception as exc:
            return {"success": False, "error": f"Extraction error: {exc}", "text": "", "metadata": {}}

    # ------------------------------------------------------------------ #
    # PDF extraction — lightweight for 2vCPU Linux                         #
    # ------------------------------------------------------------------ #

    async def _extract_from_pdf(
        self,
        file_content: Any,
        filename: str,
        vision_callback=None,  # ignored — pytesseract OCR used instead
    ) -> Dict[str, Any]:
        # STEP 2: opening PDF
        logger.info(f"STEP 2: opening PDF {filename}")

        metadata: Dict[str, Any] = {"filename": filename, "format": "pdf"}
        is_path = isinstance(file_content, (str, Path))

        # Phase 1: Fast text extraction via PyMuPDF → pdfplumber → PyPDF2
        page_texts, num_pages = await self._extract_text_with_fallback(file_content, is_path)

        # Phase 2: metadata
        try:
            pdf_meta = await asyncio.to_thread(_pypdf2_metadata, file_content, is_path)
            metadata.update(pdf_meta)
            if num_pages == 0:
                num_pages = pdf_meta.get("num_pages", 0)
        except Exception:
            pass

        # Phase 3: Optional OCR for sparse/scanned pages (page mapping accuracy).
        # Extracted to a helper to keep this function's cognitive complexity low.
        ocr_pages_detected = ocr_pages_processed = ocr_pages_skipped = 0
        if getattr(settings, "ENABLE_PAGE_OCR", False):
            ocr_pages_detected, ocr_pages_processed, ocr_pages_skipped = await self._apply_page_ocr(
                file_content, is_path, page_texts
            )

        full_text = "\n\n".join(t for t in page_texts if t.strip())

        # STEP 6: extraction complete
        logger.info(f"STEP 6: extraction complete | pages={num_pages} | chars={len(full_text)}")

        metadata.update(
            {
                "num_pages": num_pages or len(page_texts),
                "char_count": len(full_text),
                "word_count": len(full_text.split()),
                "image_pages": ocr_pages_processed,
                "ocr_pages_detected": ocr_pages_detected,
                "ocr_pages_skipped": ocr_pages_skipped,
                "ocr_page_limit": MAX_OCR_PAGES,
            }
        )

        # Surface OCR truncation so the user isn't silently given a partial parse.
        if ocr_pages_skipped > 0:
            metadata.setdefault("warnings", []).append(
                f"This document has {ocr_pages_detected} scanned/image page(s), but only the first "
                f"{MAX_OCR_PAGES} were processed by OCR; {ocr_pages_skipped} page(s) were not "
                f"text-extracted. Split the document into smaller files (or raise the OCR page "
                f"limit) to capture every page."
            )

        if not full_text.strip():
            return {
                "success": False,
                "error": "Could not extract text from PDF (text extraction and OCR both failed).",
                "text": "",
                "metadata": metadata,
            }

        return {
            "success": True,
            "text": full_text,
            "metadata": metadata,
            "page_texts": page_texts,
            "error": None,
        }

    async def _apply_page_ocr(self, file_content: Any, is_path: bool, page_texts: list) -> tuple:
        """
        OCR sparse/scanned pages in place (updates page_texts). Returns
        (detected, processed, skipped) page counts. Fail-open: any error leaves
        the text extraction untouched.
        """
        detected = processed = skipped = 0
        try:
            image_pages = await self._detect_image_pages_smart(file_content, is_path, page_texts)
            if not image_pages:
                return 0, 0, 0
            detected = len(image_pages)
            if detected > MAX_OCR_PAGES:
                skipped = detected - MAX_OCR_PAGES
                logger.warning(
                    "PDF has %d scanned page(s); OCR capped at %d (%d not text-extracted)",
                    detected,
                    MAX_OCR_PAGES,
                    skipped,
                )
            image_pages = image_pages[:MAX_OCR_PAGES]
            processed = len(image_pages)
            ocr_texts = await self._ocr_specific_pages(file_content, is_path, image_pages)
            for idx, ocr_text in zip(image_pages, ocr_texts):
                if ocr_text and len(ocr_text.strip()) > len(page_texts[idx].strip()):
                    page_texts[idx] = ocr_text
        except Exception as exc:
            logger.warning("Page OCR failed: %s", exc)
        return detected, processed, skipped

    # ------------------------------------------------------------------ #
    # Per-page OCR — GPU-backed external OCR microservice                  #
    # ------------------------------------------------------------------ #

    async def _ocr_specific_pages(
        self,
        file_content: Any,
        is_path: bool,
        page_indices: List[int],
    ) -> List[str]:
        """
        OCR specific page indices.

        Pages are rendered to PNG with PyMuPDF (single open, no pdftoppm/poppler
        needed). By default this runs entirely in-process via EasyOCR (falls
        back to Tesseract) — no separate service to install or configure,
        model weights auto-download on first use. If OCR_SERVICE_URL is
        explicitly set, an external GPU-backed OCR microservice is used
        instead (useful for high-volume deployments).
        """
        if not page_indices:
            return []

        # Render all requested pages to PNG bytes in one PyMuPDF pass
        def _render_pages() -> List[bytes]:
            import fitz

            doc = fitz.open(str(file_content)) if is_path else fitz.open(stream=file_content, filetype="pdf")
            mat = fitz.Matrix(100 / 72, 100 / 72)  # 100 DPI
            out: List[bytes] = []
            for idx in page_indices:
                try:
                    pix = doc[idx].get_pixmap(matrix=mat)
                    out.append(pix.tobytes("png"))
                except Exception as exc:
                    logger.warning("Page render failed idx=%d: %s", idx, exc)
                    out.append(b"")
            doc.close()
            return out

        page_images = await asyncio.to_thread(_render_pages)

        ocr_url = getattr(settings, "OCR_SERVICE_URL", "").rstrip("/")
        if ocr_url:
            return await self._ocr_via_external_service(page_images, ocr_url)
        return await self._ocr_via_local_engine(page_images)

    async def _ocr_via_local_engine(self, page_images: List[bytes]) -> List[str]:
        """Run OCR locally (EasyOCR/Tesseract) in a background thread — no network hop."""
        try:
            return await asyncio.to_thread(_local_ocr_batch, page_images)
        except Exception as exc:
            logger.warning("Local OCR batch failed: %s", exc)
            return [""] * len(page_images)

    async def _ocr_via_external_service(self, page_images: List[bytes], ocr_url: str) -> List[str]:
        """Send rendered pages to an external OCR microservice in batches of ≤20."""
        api_key = getattr(settings, "OCR_SERVICE_API_KEY", "")
        results: List[str] = [""] * len(page_images)

        async def _post_batch(imgs: List[bytes], start: int) -> None:
            files = [("files", (f"page_{start + i}.png", img, "image/png")) for i, img in enumerate(imgs) if img]
            if not files:
                return
            try:
                import httpx

                async with httpx.AsyncClient(timeout=60.0) as client:
                    resp = await client.post(
                        f"{ocr_url}/ocr/batch",
                        headers={"X-API-Key": api_key},
                        files=files,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                for i, item in enumerate(data.get("results", [])):
                    results[start + i] = item.get("full_text") or ""
            except Exception as exc:
                logger.warning("OCR batch [%d..%d] failed: %s", start, start + len(imgs), exc)

        await asyncio.gather(
            *(_post_batch(page_images[s : s + _OCR_BATCH_SIZE], s) for s in range(0, len(page_images), _OCR_BATCH_SIZE))
        )

        return results

    # ------------------------------------------------------------------ #
    # Image file extraction                                                #
    # ------------------------------------------------------------------ #

    async def _extract_from_image(self, file_content: Any, filename: str) -> Dict[str, Any]:
        fmt = Path(filename).suffix.lower().lstrip(".")
        metadata: Dict[str, Any] = {"filename": filename, "format": fmt}

        if not getattr(settings, "ENABLE_PAGE_OCR", False):
            return {
                "success": False,
                "error": "OCR is disabled (set ENABLE_PAGE_OCR=true); image extraction is not supported.",
                "text": "",
                "metadata": metadata,
            }

        try:
            raw = Path(str(file_content)).read_bytes() if isinstance(file_content, (str, Path)) else file_content
            text = await self._ocr_via_local_engine([raw])
            text = (text[0] if text else "").strip()
            if not text:
                return {
                    "success": False,
                    "error": "OCR produced no text for this image.",
                    "text": "",
                    "metadata": metadata,
                }
            metadata.update({"char_count": len(text), "word_count": len(text.split())})
            return {"success": True, "text": text, "metadata": metadata, "error": None}
        except Exception as exc:
            return {"success": False, "error": f"Image OCR error: {exc}", "text": "", "metadata": metadata}

    # ------------------------------------------------------------------ #
    # DOCX                                                                 #
    # ------------------------------------------------------------------ #

    async def _extract_from_docx(self, file_content: Any, filename: str) -> Dict[str, Any]:
        def _run():
            doc = (
                docx.Document(str(file_content))
                if isinstance(file_content, (str, Path))
                else docx.Document(io.BytesIO(file_content))
            )
            paras = [p.text for p in doc.paragraphs if p.text.strip()]
            tables = []
            for tbl in doc.tables:
                for row in tbl.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        tables.append(" | ".join(cells))
            text = "\n".join(paras)
            if tables:
                text += "\n\n" + "\n".join(tables)
            meta: Dict[str, Any] = {
                "filename": filename,
                "format": "docx",
                "num_paragraphs": len(paras),
                "num_tables": len(doc.tables),
                "char_count": len(text),
                "word_count": len(text.split()),
            }
            try:
                cp = doc.core_properties
                meta.update(
                    {
                        "title": cp.title or "",
                        "author": cp.author or "",
                        "subject": cp.subject or "",
                    }
                )
            except Exception:
                pass
            return text, meta

        try:
            text, meta = await asyncio.to_thread(_run)
            return {"success": True, "text": text, "metadata": meta, "error": None}
        except Exception as exc:
            return {"success": False, "error": f"DOCX error: {exc}", "text": "", "metadata": {}}

    # ------------------------------------------------------------------ #
    # TXT                                                                  #
    # ------------------------------------------------------------------ #

    async def _extract_from_txt(self, file_content: Any, filename: str) -> Dict[str, Any]:
        try:
            raw = Path(str(file_content)).read_bytes() if isinstance(file_content, (str, Path)) else file_content
            text = None
            for enc in ("utf-8", "latin-1", "cp1252"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                return {"success": False, "error": "Cannot decode text file", "text": "", "metadata": {}}
            meta = {
                "filename": filename,
                "format": "txt",
                "char_count": len(text),
                "word_count": len(text.split()),
                "line_count": text.count("\n"),
            }
            return {"success": True, "text": text, "metadata": meta, "error": None}
        except Exception as exc:
            return {"success": False, "error": f"TXT error: {exc}", "text": "", "metadata": {}}

    # ------------------------------------------------------------------ #
    # PyMuPDF helpers                                                      #
    # ------------------------------------------------------------------ #

    async def _extract_text_with_fallback(
        self,
        file_content: Any,
        is_path: bool,
    ) -> Tuple[List[str], int]:
        """Extract per-page text using PyMuPDF (sole extraction method for low-CPU servers)."""
        try:
            loop = asyncio.get_event_loop()
            page_texts, num_pages = await loop.run_in_executor(_process_pool, _pymupdf_extract, file_content, is_path)
            for page_num, text in enumerate(page_texts):
                logger.info(f"STEP 3: extracting page {page_num + 1} | chars={len(text)}")
            return page_texts, num_pages
        except Exception as exc:
            logger.error("PyMuPDF extraction failed: %s", exc)
            return [], 0

    async def _detect_image_pages_smart(
        self,
        file_content: Any,
        is_path: bool,
        page_texts: List[str],
    ) -> List[int]:
        """
        Detect image pages from already-extracted page_texts (no second PyMuPDF pass).
        Pages with fewer than IMAGE_PAGE_THRESHOLD chars are treated as scanned pages.
        """
        return [i for i, t in enumerate(page_texts) if len(t.strip()) < IMAGE_PAGE_THRESHOLD]

    # ------------------------------------------------------------------ #
    # Text utilities (used by rfp_parser)                                  #
    # ------------------------------------------------------------------ #

    def clean_text(self, text: str) -> str:
        text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F]", "", text)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def chunk_text(
        self,
        text: str,
        chunk_size: int = 1000,
        overlap: int = 200,
        preserve_sentences: bool = True,
    ) -> List[Dict[str, Any]]:
        # STEP 7: chunking
        logger.info(f"STEP 7: chunking | text_length={len(text)} | chunk_size={chunk_size} | overlap={overlap}")

        if not text:
            return []
        chunks: List[Dict[str, Any]] = []
        if preserve_sentences:
            sentences = re.split(r"(?<=[.!?])\s+", text)
            current = ""
            idx = 0
            for sent in sentences:
                if len(sent) > chunk_size:
                    if current:
                        chunks.append(
                            {"chunk_index": idx, "text": current.strip(), "char_count": len(current), "start_pos": 0}
                        )
                        idx += 1
                        current = ""
                    for start in range(0, len(sent), chunk_size - overlap):
                        part = sent[start : start + chunk_size]
                        chunks.append(
                            {"chunk_index": idx, "text": part.strip(), "char_count": len(part), "start_pos": 0}
                        )
                        idx += 1
                    continue
                if len(current) + len(sent) <= chunk_size:
                    current += sent + " "
                else:
                    if current:
                        chunks.append(
                            {"chunk_index": idx, "text": current.strip(), "char_count": len(current), "start_pos": 0}
                        )
                        idx += 1
                    current = (current[-overlap:] if overlap and current else "") + sent + " "
            if current:
                chunks.append({"chunk_index": idx, "text": current.strip(), "char_count": len(current), "start_pos": 0})
        else:
            start = 0
            idx = 0
            while start < len(text):
                end = min(start + chunk_size, len(text))
                chunks.append(
                    {"chunk_index": idx, "text": text[start:end], "char_count": end - start, "start_pos": start}
                )
                idx += 1
                start += chunk_size - overlap

        # STEP 8: chunks count
        logger.info(f"STEP 8: chunks={len(chunks)}")

        return chunks

    def extract_metadata_from_text(self, text: str) -> Dict[str, Any]:
        meta: Dict[str, Any] = {
            "word_count": len(text.split()),
            "char_count": len(text),
            "line_count": text.count("\n"),
        }
        dates = re.findall(r"\b\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b|\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b", text)
        if dates:
            meta["dates_found"] = dates[:5]
        emails = list(set(re.findall(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", text)))
        if emails:
            meta["emails_found"] = emails[:3]
        return meta


# ------------------------------------------------------------------ #
# Thread-safe helpers (called via asyncio.to_thread / process pool)    #
# ------------------------------------------------------------------ #


def _pypdf2_metadata(file_content: Any, is_path: bool) -> Dict[str, Any]:
    try:
        if is_path:
            with open(str(file_content), "rb") as f:
                reader = PyPDF2.PdfReader(f)
                m: Any = reader.metadata or {}
                return {
                    "num_pages": len(reader.pages),
                    "title": m.get("/Title", ""),
                    "author": m.get("/Author", ""),
                    "subject": m.get("/Subject", ""),
                }
        else:
            reader = PyPDF2.PdfReader(io.BytesIO(file_content))
            m = reader.metadata or {}
            return {
                "num_pages": len(reader.pages),
                "title": m.get("/Title", ""),
                "author": m.get("/Author", ""),
                "subject": m.get("/Subject", ""),
            }
    except Exception:
        return {}


def _pymupdf_extract(
    file_content: Any,
    is_path: bool,
) -> Tuple[List[str], int]:
    """
    Extract per-page text using PyMuPDF (fitz).
    3-5x faster than pdfplumber for text-rich documents.
    """
    import fitz  # PyMuPDF

    if is_path:
        doc = fitz.open(str(file_content))
    else:
        doc = fitz.open(stream=file_content, filetype="pdf")

    page_texts: List[str] = []
    for page in doc:
        text = page.get_text("text")  # fastest mode
        page_texts.append(text or "")
    num_pages = len(page_texts)
    doc.close()
    return page_texts, num_pages


# _detect_image_pages_fitz removed — image page detection now uses the already-extracted
# page_texts char count heuristic in _detect_image_pages_smart, avoiding a second PyMuPDF pass.


document_service = DocumentService()
