from __future__ import annotations

import csv
import os
import re
from datetime import date, datetime
from io import BytesIO, StringIO
from typing import Any, Dict, Iterable, List, Optional
from xml.sax.saxutils import escape as xml_escape

from app.services.ai_service import _clean_text
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    KeepTogether,
    ListFlowable,
    ListItem,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

# Logo path: app/services/export_service.py -> repo root -> assets/logo.png
_LOGO_PATH = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "assets", "logo.png"))


# Professional neutral palette. Kept conservative for government/RFP documents.
PAGE_W, PAGE_H = A4
BLACK = colors.HexColor("#111827")
INK = colors.HexColor("#1F2937")
MUTED = colors.HexColor("#6B7280")
RULE = colors.HexColor("#D1D5DB")
SOFT = colors.HexColor("#F3F4F6")
SOFTER = colors.HexColor("#F9FAFB")
WHITE = colors.white
ACCENT = colors.HexColor("#0F766E")
ACCENT_DARK = colors.HexColor("#115E59")
WARN = colors.HexColor("#92400E")


class ExportService:
    """Service for exporting RFP responses to DOCX, PDF, CSV, and XLSX."""

    BRAND_NAME = "clarity2cloud technology pvt limited"
    BRAND_WEBSITE = "smartrfp.yourdomain.com"  # Change to your domain

    def __init__(self) -> None:
        self.default_font = "Calibri"
        self.default_font_size = 10.5

    # ---------------------------------------------------------------------
    # Shared helpers
    # ---------------------------------------------------------------------
    def _text(self, value: Any, default: str = "") -> str:
        if value is None:
            return default
        text = str(value)
        replacements = {
            "â€”": "-",
            "â€“": "-",
            "â€¢": "-",
            "Â·": "-",
            "â€™": "'",
            "â€œ": '"',
            "â€�": '"',
            "â€˜": "'",
            "â€": '"',
            "â”€": "-",
            "\u00a0": " ",
        }
        for bad, good in replacements.items():
            text = text.replace(bad, good)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return _clean_text(value, default)

    def _date_text(self, value: Any = None) -> str:
        if isinstance(value, datetime):
            return value.strftime("%B %d, %Y")
        if isinstance(value, date):
            return value.strftime("%B %d, %Y")
        if value:
            raw = self._text(value)
            for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y", "%m/%d/%Y"):
                try:
                    return datetime.strptime(raw[:19], fmt).strftime("%B %d, %Y")
                except ValueError:
                    pass
            return raw
        return datetime.now().strftime("%B %d, %Y")

    def _critical_dates(self, rfp_data: Dict[str, Any]) -> Dict[str, Any]:
        meta = rfp_data.get("metadata") if isinstance(rfp_data, dict) else {}
        if not isinstance(meta, dict):
            meta = {}
        cd = meta.get("critical_dates") or {}
        return cd if isinstance(cd, dict) else {}

    def _submission_date_value(self, rfp_data: Dict[str, Any]) -> Any:
        cd = self._critical_dates(rfp_data)
        # Back-compat: some callers may have flattened fields.
        return rfp_data.get("deadline") or rfp_data.get("submission_deadline") or cd.get("submission_deadline") or ""

    def _critical_date_rows(
        self, rfp_data: Dict[str, Any]
    ) -> List[tuple[str, str]]:
        cd = self._critical_dates(rfp_data)
        rows = [
            (
                "Submission Deadline",
                self._date_text(cd.get("submission_deadline")) if cd.get("submission_deadline") else "",
            ),
            ("Bid Opening", self._date_text(cd.get("bid_opening")) if cd.get("bid_opening") else ""),
            ("Pre-Bid Meeting", self._date_text(cd.get("pre_bid_meeting")) if cd.get("pre_bid_meeting") else ""),
            ("Project Start", self._date_text(cd.get("project_start")) if cd.get("project_start") else ""),
            ("Project End", self._date_text(cd.get("project_end")) if cd.get("project_end") else ""),
        ]
        return [(k, v) for k, v in rows if v]

    def _rfp_title(self, rfp_data: Dict[str, Any]) -> str:
        return self._text(
            rfp_data.get("title") or rfp_data.get("name") or rfp_data.get("document_name") or "RFP Response"
        )

    def _org_name(self, organization_info: Optional[Dict[str, Any]]) -> str:
        return self._text(
            (organization_info or {}).get("name")
            or (organization_info or {}).get("company_name")
            or "clarity2cloud technology"
        )

    def _answer_map(self, answers: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        for answer in answers or []:
            qid = answer.get("question_id") or answer.get("questionId")
            if qid is not None:
                result[str(qid)] = answer
        return result

    def _answer_for(
        self,
        question: Dict[str, Any],
        answer_by_id: Dict[str, Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        qid = question.get("id") or question.get("question_id")
        if qid is None:
            return None
        return answer_by_id.get(str(qid))

    def _question_no(self, question: Dict[str, Any], index: int) -> str:
        return self._text(
            question.get("question_number") or question.get("number") or question.get("reference") or f"Q{index + 1}"
        )

    def _priority_rank(self, priority: str) -> int:
        p = self._text(priority).lower()
        if "mandatory" in p or "critical" in p:
            return 0
        if "important" in p or "high" in p:
            return 1
        if "optional" in p or "low" in p:
            return 3
        return 2

    def _sorted_questions(self, questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return sorted(
            questions or [],
            key=lambda q: (
                self._priority_rank(q.get("priority", "")),
                self._text(q.get("section_name", "General")).lower(),
                self._text(q.get("question_number", q.get("number", ""))),
            ),
        )

    def _section_counts(self, questions: List[Dict[str, Any]]) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for q in questions or []:
            section = self._text(q.get("section_name"), "General")
            counts[section] = counts.get(section, 0) + 1
        return counts

    def _source_text(self, sources: Any) -> str:
        if not sources:
            return ""
        if isinstance(sources, str):
            return self._text(sources)
        labels: List[str] = []
        if isinstance(sources, Iterable):
            for source in sources:
                if isinstance(source, dict):
                    labels.append(
                        self._text(
                            source.get("source")
                            or source.get("title")
                            or source.get("filename")
                            or source.get("name")
                            or "Source"
                        )
                    )
                else:
                    labels.append(self._text(source))
        return "; ".join([label for label in labels if label])

    def _html(self, value: Any) -> str:
        text = xml_escape(self._text(value))
        text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
        text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)
        return text

    def _plain_markdown_line(self, line: str) -> str:
        line = self._text(line)
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)
        line = re.sub(r"^\s*[-*]\s+", "", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)
        line = re.sub(r"__(.+?)__", r"\1", line)
        return line.strip()

    # ---------------------------------------------------------------------
    # DOCX generation
    # ---------------------------------------------------------------------
    def _load_org_template(self, organization_id: Optional[str]) -> Optional[Document]:
        if not organization_id:
            return None
        try:
            from app.core.database import supabase

            res = (
                supabase.table("templates")
                .select("*")
                .eq("organization_id", organization_id)
                .eq("is_default", True)
                .execute()
            )
            if not res.data:
                return None

            tmpl = res.data[0]
            cfg = tmpl.get("config") or {}
            file_path = cfg.get("file_path") or cfg.get("logo_filename")
            if not file_path:
                return None

            file_bytes = supabase.storage.from_("documents").download(file_path)
            if not file_bytes:
                return None
            return Document(BytesIO(file_bytes))
        except Exception:
            return None

    def _apply_template_config(self, doc: Document, config: Dict[str, Any]) -> None:
        # The generated export keeps a strict RFP format. This hook remains for
        # compatibility with callers that pass template_config.
        return None

    def _set_cell_shading(self, cell: Any, fill: str) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:fill"), fill)
        tc_pr.append(shd)

    def _set_cell_border(self, cell: Any, color: str = "D1D5DB", size: str = "6") -> None:
        tc = cell._tc
        tc_pr = tc.get_or_add_tcPr()
        borders = tc_pr.first_child_found_in("w:tcBorders")
        if borders is None:
            borders = OxmlElement("w:tcBorders")
            tc_pr.append(borders)
        for edge in ("top", "left", "bottom", "right"):
            tag = f"w:{edge}"
            element = borders.find(qn(tag))
            if element is None:
                element = OxmlElement(tag)
                borders.append(element)
            element.set(qn("w:val"), "single")
            element.set(qn("w:sz"), size)
            element.set(qn("w:space"), "0")
            element.set(qn("w:color"), color)

    def _setup_docx_styles(self, doc: Document) -> None:
        styles = doc.styles

        normal = styles["Normal"]
        normal.font.name = self.default_font
        normal._element.rPr.rFonts.set(qn("w:eastAsia"), self.default_font)
        normal.font.size = Pt(self.default_font_size)
        normal.font.color.rgb = RGBColor(31, 41, 55)
        normal.paragraph_format.line_spacing = 1.12
        normal.paragraph_format.space_after = Pt(7)

        for style_name, size, color in [
            ("Heading 1", 17, RGBColor(17, 24, 39)),
            ("Heading 2", 13, RGBColor(15, 118, 110)),
            ("Heading 3", 11, RGBColor(31, 41, 55)),
        ]:
            style = styles[style_name]
            style.font.name = self.default_font
            style._element.rPr.rFonts.set(qn("w:eastAsia"), self.default_font)
            style.font.bold = True
            style.font.size = Pt(size)
            style.font.color.rgb = color
            style.paragraph_format.space_before = Pt(14 if style_name == "Heading 1" else 8)
            style.paragraph_format.space_after = Pt(5)

    def _setup_docx_sections(
        self,
        doc: Document,
        rfp_data: Dict[str, Any],
        org_info: Optional[Dict[str, Any]],
    ) -> None:
        title = self._rfp_title(rfp_data)
        for section in doc.sections:
            section.top_margin = Inches(0.72)
            section.bottom_margin = Inches(0.72)
            section.left_margin = Inches(0.75)
            section.right_margin = Inches(0.75)
            section.different_first_page_header_footer = True

            header = section.header
            header.is_linked_to_previous = False
            header.paragraphs[0].clear()
            p = header.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.tab_stops.add_tab_stop(Inches(6.45), WD_ALIGN_PARAGRAPH.RIGHT)

            logo_path = os.path.normpath(_LOGO_PATH)
            if os.path.isfile(logo_path):
                try:
                    p.add_run().add_picture(logo_path, height=Inches(0.24))
                    p.add_run("  ")
                except Exception:
                    pass
            brand = p.add_run(self.BRAND_NAME)
            brand.bold = True
            brand.font.size = Pt(8.5)
            brand.font.color.rgb = RGBColor(17, 24, 39)
            p.add_run("\t")
            r = p.add_run(f"Proposal: {title[:64]}")
            r.font.size = Pt(8)
            r.font.color.rgb = RGBColor(107, 114, 128)

            footer = section.footer
            footer.is_linked_to_previous = False
            footer.paragraphs[0].clear()
            fp = footer.paragraphs[0]
            fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = fp.add_run("CONFIDENTIAL | ")
            r.font.size = Pt(8)
            r.font.color.rgb = RGBColor(107, 114, 128)
            self._add_page_number(fp)
            r = fp.add_run(f" | {self._org_name(org_info)}")
            r.font.size = Pt(8)
            r.font.color.rgb = RGBColor(107, 114, 128)

    def _add_page_number(self, paragraph: Any) -> None:
        run = paragraph.add_run()
        fld_begin = OxmlElement("w:fldChar")
        fld_begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = "PAGE"
        fld_end = OxmlElement("w:fldChar")
        fld_end.set(qn("w:fldCharType"), "end")
        run._r.append(fld_begin)
        run._r.append(instr)
        run._r.append(fld_end)

    def _add_docx_cover(
        self,
        doc: Document,
        rfp_data: Dict[str, Any],
        org_info: Optional[Dict[str, Any]],
        questions: List[Dict[str, Any]],
    ) -> None:
        title = self._rfp_title(rfp_data)
        org_name = self._org_name(org_info)

        for _ in range(4):
            doc.add_paragraph()

        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        logo_path = os.path.normpath(_LOGO_PATH)
        if os.path.isfile(logo_path):
            try:
                p.add_run().add_picture(logo_path, width=Inches(1.55))
            except Exception:
                pass

        p = doc.add_paragraph("Proposal Response")
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.runs[0]
        r.bold = True
        r.font.size = Pt(28)
        r.font.color.rgb = RGBColor(17, 24, 39)

        p = doc.add_paragraph(title)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.runs[0]
        r.font.size = Pt(15)
        r.font.color.rgb = RGBColor(75, 85, 99)

        doc.add_paragraph()
        table = doc.add_table(rows=0, cols=2)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.allow_autofit = False
        details = [
            ("Prepared for", self._text(rfp_data.get("issuer") or rfp_data.get("client"), "RFP Issuing Authority")),
            ("Prepared by", org_name),
            ("RFP Reference", self._text(rfp_data.get("rfp_number") or rfp_data.get("reference_no"), "N/A")),
            ("Submission Date", self._date_text(self._submission_date_value(rfp_data))),
            ("Generated On", self._date_text()),
            ("Requirements", f"{len(questions)} items"),
        ]
        for label, value in self._critical_date_rows(rfp_data):
            if label == "Submission Deadline":
                continue
            details.append((label, value))
        for label, value in details:
            cells = table.add_row().cells
            cells[0].width = Inches(1.65)
            cells[1].width = Inches(4.25)
            cells[0].text = label
            cells[1].text = value
            self._set_cell_shading(cells[0], "F3F4F6")
            for cell in cells:
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                self._set_cell_border(cell)
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.space_after = Pt(0)
                    for run in paragraph.runs:
                        run.font.size = Pt(9.5)
                for run in cells[0].paragraphs[0].runs:
                    run.bold = True
                    run.font.color.rgb = RGBColor(17, 24, 39)

        doc.add_paragraph()
        p = doc.add_paragraph("CONFIDENTIAL - FOR AUTHORISED RECIPIENT ONLY")
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.runs[0].font.size = Pt(8)
        p.runs[0].font.color.rgb = RGBColor(107, 114, 128)

    def _add_docx_overview(
        self,
        doc: Document,
        rfp_data: Dict[str, Any],
        questions: List[Dict[str, Any]],
        answers: List[Dict[str, Any]],
    ) -> None:
        answer_by_id = self._answer_map(answers)
        answered = sum(1 for q in questions if self._answer_for(q, answer_by_id))
        mandatory = sum(1 for q in questions if "mandatory" in self._text(q.get("priority")).lower())
        title = self._rfp_title(rfp_data)

        doc.add_heading("Executive Summary", level=1)
        doc.add_paragraph(
            f"This proposal has been prepared in response to {title}. "
            f"It addresses {len(questions)} identified requirements, including "
            f"{mandatory} mandatory items. {answered} requirements currently include "
            "a completed response. The document is structured to provide a clear "
            "compliance overview followed by detailed answers for evaluation."
        )

        doc.add_heading("Compliance Snapshot", level=2)
        table = doc.add_table(rows=1, cols=3)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Table Grid"
        headers = ["Requirement Area", "Count", "Status"]
        for idx, header in enumerate(headers):
            cell = table.rows[0].cells[idx]
            cell.text = header
            self._set_cell_shading(cell, "111827")
            for run in cell.paragraphs[0].runs:
                run.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)

        for section, count in sorted(self._section_counts(questions).items()):
            cells = table.add_row().cells
            cells[0].text = section
            cells[1].text = str(count)
            cells[2].text = "Addressed"
            for cell in cells:
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                self._set_cell_border(cell)
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.space_after = Pt(0)

    def _add_docx_requirement_matrix(
        self,
        doc: Document,
        questions: List[Dict[str, Any]],
        answers: List[Dict[str, Any]],
    ) -> None:
        answer_by_id = self._answer_map(answers)
        doc.add_heading("Requirements Compliance Matrix", level=1)

        table = doc.add_table(rows=1, cols=5)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Table Grid"
        headers = ["Ref.", "Requirement", "Section", "Priority", "Status"]
        for idx, header in enumerate(headers):
            cell = table.rows[0].cells[idx]
            cell.text = header
            self._set_cell_shading(cell, "111827")
            for run in cell.paragraphs[0].runs:
                run.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)

        for i, question in enumerate(self._sorted_questions(questions)):
            answer = self._answer_for(question, answer_by_id)
            cells = table.add_row().cells
            cells[0].text = self._question_no(question, i)
            cells[1].text = self._text(question.get("question_text"), "Requirement not provided")
            cells[2].text = self._text(question.get("section_name"), "General")
            cells[3].text = self._text(question.get("priority"), "Standard")
            cells[4].text = "Compliant" if answer else "Pending"
            for idx, cell in enumerate(cells):
                self._set_cell_border(cell)
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.space_after = Pt(0)
                    if idx in (0, 3, 4):
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    for run in paragraph.runs:
                        run.font.size = Pt(8.5)

    def _add_docx_responses(
        self,
        doc: Document,
        questions: List[Dict[str, Any]],
        answers: List[Dict[str, Any]],
    ) -> None:
        answer_by_id = self._answer_map(answers)
        doc.add_heading("Detailed Responses", level=1)

        current_section = None
        for i, question in enumerate(self._sorted_questions(questions)):
            section = self._text(question.get("section_name"), "General")
            if section != current_section:
                current_section = section
                doc.add_heading(section, level=2)

            q_no = self._question_no(question, i)
            q_text = self._text(question.get("question_text"), "Requirement not provided")
            priority = self._text(question.get("priority"), "Standard")

            q_table = doc.add_table(rows=2, cols=1)
            q_table.alignment = WD_TABLE_ALIGNMENT.CENTER
            header = q_table.rows[0].cells[0]
            header.text = f"{q_no} | {priority}"
            self._set_cell_shading(header, "0F766E")
            self._set_cell_border(header, "0F766E")
            for run in header.paragraphs[0].runs:
                run.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)
                run.font.size = Pt(9)

            body = q_table.rows[1].cells[0]
            body.text = q_text
            self._set_cell_shading(body, "F9FAFB")
            self._set_cell_border(body)
            for run in body.paragraphs[0].runs:
                run.bold = True
                run.font.size = Pt(9.5)

            answer = self._answer_for(question, answer_by_id)
            answer_text = self._text(
                (answer or {}).get("answer_text") or (answer or {}).get("response"),
                "Response pending.",
            )
            self._add_docx_answer_text(doc, answer_text)

            meta = self._answer_meta(answer)
            if meta:
                p = doc.add_paragraph(meta)
                p.runs[0].italic = True
                p.runs[0].font.size = Pt(8.5)
                p.runs[0].font.color.rgb = RGBColor(107, 114, 128)

            doc.add_paragraph()

    def _add_docx_answer_text(self, doc: Document, answer_text: str) -> None:
        lines = answer_text.split("\n")
        buffer: List[str] = []

        def flush() -> None:
            if not buffer:
                return
            text = " ".join(buffer).strip()
            buffer.clear()
            if text:
                doc.add_paragraph(self._plain_markdown_line(text))

        for line in lines:
            stripped = line.strip()
            if not stripped:
                flush()
                continue
            if re.match(r"^\s{0,3}#{1,6}\s+", stripped):
                flush()
                doc.add_heading(self._plain_markdown_line(stripped), level=3)
            elif re.match(r"^\s*[-*]\s+", stripped):
                flush()
                doc.add_paragraph(self._plain_markdown_line(stripped), style="List Bullet")
            else:
                buffer.append(stripped)
        flush()

    def _answer_meta(self, answer: Optional[Dict[str, Any]]) -> str:
        if not answer:
            return ""
        meta = []
        confidence = answer.get("confidence") or answer.get("confidence_score")
        if confidence not in (None, ""):
            meta.append(f"Confidence: {self._text(confidence)}")
        status = answer.get("status")
        if status:
            meta.append(f"Status: {self._text(status)}")
        red_flags = self._text(answer.get("red_flags") or answer.get("redFlags"))
        if red_flags and red_flags.lower() not in {"none", "n/a", "na", "no"}:
            meta.append(f"Note: {red_flags}")
        sources = self._source_text(answer.get("sources"))
        if sources:
            meta.append(f"Sources: {sources}")
        return " | ".join(meta)

    def _add_docx_appendix(self, doc: Document) -> None:
        doc.add_heading("Appendix", level=1)
        doc.add_paragraph(
            "Additional supporting documentation, certifications, product literature, "
            "and clarifications can be provided upon request."
        )

    async def generate_docx(
        self,
        rfp_data: Dict[str, Any],
        questions: List[Dict[str, Any]],
        answers: List[Dict[str, Any]],
        organization_info: Optional[Dict[str, Any]] = None,
        template_config: Optional[Dict[str, Any]] = None,
    ) -> BytesIO:
        try:
            org_id = (organization_info or {}).get("id") or (rfp_data or {}).get("organization_id")
            doc = self._load_org_template(org_id) or Document()

            if template_config:
                self._apply_template_config(doc, template_config)

            self._setup_docx_styles(doc)
            self._setup_docx_sections(doc, rfp_data, organization_info)
            self._add_docx_cover(doc, rfp_data, organization_info, questions)
            doc.add_section(WD_SECTION.NEW_PAGE)
            self._setup_docx_sections(doc, rfp_data, organization_info)
            self._add_docx_overview(doc, rfp_data, questions, answers)
            doc.add_page_break()
            self._add_docx_requirement_matrix(doc, questions, answers)
            doc.add_page_break()
            self._add_docx_responses(doc, questions, answers)
            doc.add_page_break()
            self._add_docx_appendix(doc)

            output = BytesIO()
            doc.save(output)
            output.seek(0)
            return output
        except Exception as e:
            raise Exception(f"DOCX generation failed: {str(e)}")

    # ---------------------------------------------------------------------
    # PDF generation
    # ---------------------------------------------------------------------
    def _pdf_styles(self) -> Dict[str, ParagraphStyle]:
        base = getSampleStyleSheet()
        return {
            "cover_kicker": ParagraphStyle(
                "CoverKicker",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=9,
                leading=12,
                textColor=ACCENT_DARK,
                alignment=TA_CENTER,
                spaceAfter=12,
            ),
            "cover_title": ParagraphStyle(
                "CoverTitle",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=30,
                leading=35,
                textColor=BLACK,
                alignment=TA_CENTER,
                spaceAfter=10,
            ),
            "cover_subtitle": ParagraphStyle(
                "CoverSubtitle",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=14,
                leading=20,
                textColor=MUTED,
                alignment=TA_CENTER,
                spaceAfter=24,
            ),
            "h1": ParagraphStyle(
                "H1",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=16,
                leading=21,
                textColor=BLACK,
                spaceBefore=6,
                spaceAfter=8,
            ),
            "h2": ParagraphStyle(
                "H2",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=12,
                leading=16,
                textColor=ACCENT_DARK,
                spaceBefore=12,
                spaceAfter=6,
            ),
            "h3": ParagraphStyle(
                "H3",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=10.2,
                leading=14,
                textColor=BLACK,
                spaceBefore=7,
                spaceAfter=4,
            ),
            "body": ParagraphStyle(
                "Body",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=9.6,
                leading=14.2,
                textColor=INK,
                alignment=TA_JUSTIFY,
                spaceAfter=7,
            ),
            "small": ParagraphStyle(
                "Small",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=8.2,
                leading=11,
                textColor=MUTED,
            ),
            "small_bold": ParagraphStyle(
                "SmallBold",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=8.2,
                leading=11,
                textColor=WHITE,
            ),
            "q_text": ParagraphStyle(
                "QuestionText",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=9.4,
                leading=13.2,
                textColor=BLACK,
            ),
            "meta": ParagraphStyle(
                "Meta",
                parent=base["Normal"],
                fontName="Helvetica-Oblique",
                fontSize=8.1,
                leading=11,
                textColor=MUTED,
                spaceBefore=2,
                spaceAfter=8,
            ),
            "bullet": ParagraphStyle(
                "Bullet",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=9.4,
                leading=13.5,
                leftIndent=12,
                bulletIndent=2,
                textColor=INK,
                spaceAfter=4,
            ),
            "center_small": ParagraphStyle(
                "CenterSmall",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=8.2,
                leading=11,
                textColor=MUTED,
                alignment=TA_CENTER,
            ),
        }

    def _draw_pdf_cover(self, canvas: Any, doc: BaseDocTemplate) -> None:
        canvas.saveState()
        canvas.setFillColor(SOFTER)
        canvas.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)

        canvas.setStrokeColor(ACCENT)
        canvas.setLineWidth(3)
        canvas.line(0.72 * inch, PAGE_H - 0.74 * inch, PAGE_W - 0.72 * inch, PAGE_H - 0.74 * inch)

        logo_path = os.path.normpath(_LOGO_PATH)
        if os.path.isfile(logo_path):
            try:
                canvas.drawImage(
                    logo_path,
                    0.72 * inch,
                    PAGE_H - 0.62 * inch,
                    width=1.75 * inch,
                    height=0.42 * inch,
                    preserveAspectRatio=True,
                    mask="auto",
                )
            except Exception:
                pass

        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.setFillColor(BLACK)
        canvas.drawRightString(PAGE_W - 0.72 * inch, PAGE_H - 0.47 * inch, self.BRAND_NAME)

        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.75)
        canvas.line(0.72 * inch, 0.78 * inch, PAGE_W - 0.72 * inch, 0.78 * inch)

        canvas.setFont("Helvetica", 7.8)
        canvas.setFillColor(MUTED)
        canvas.drawCentredString(PAGE_W / 2, 0.52 * inch, "CONFIDENTIAL - FOR AUTHORISED RECIPIENT ONLY")
        canvas.restoreState()

    def _draw_pdf_page(self, canvas: Any, doc: BaseDocTemplate) -> None:
        title = self._text(getattr(doc, "rfp_title", "Proposal Response"))
        canvas.saveState()

        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.6)
        canvas.line(doc.leftMargin, PAGE_H - 0.58 * inch, PAGE_W - doc.rightMargin, PAGE_H - 0.58 * inch)

        canvas.setFont("Helvetica-Bold", 8.2)
        canvas.setFillColor(BLACK)
        canvas.drawString(doc.leftMargin, PAGE_H - 0.43 * inch, self.BRAND_NAME)

        canvas.setFont("Helvetica", 7.6)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(PAGE_W - doc.rightMargin, PAGE_H - 0.43 * inch, title[:72])

        canvas.setStrokeColor(RULE)
        canvas.line(doc.leftMargin, 0.58 * inch, PAGE_W - doc.rightMargin, 0.58 * inch)

        canvas.setFont("Helvetica", 7.7)
        canvas.setFillColor(MUTED)
        canvas.drawString(doc.leftMargin, 0.38 * inch, "CONFIDENTIAL")
        canvas.drawCentredString(PAGE_W / 2, 0.38 * inch, self.BRAND_WEBSITE)
        canvas.setFont("Helvetica-Bold", 7.7)
        canvas.setFillColor(BLACK)
        canvas.drawRightString(PAGE_W - doc.rightMargin, 0.38 * inch, f"Page {doc.page}")
        canvas.restoreState()

    def _pdf_meta_table(self, rows: List[List[str]], width: float) -> Table:
        data = [
            [
                Paragraph(f"<b>{self._html(label)}</b>", self._pdf_styles()["small"]),
                Paragraph(self._html(value), self._pdf_styles()["small"]),
            ]
            for label, value in rows
        ]
        table = Table(data, colWidths=[1.55 * inch, width - 1.55 * inch], hAlign="CENTER")
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, -1), SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                    ("INNERGRID", (0, 0), (-1, -1), 0.45, RULE),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ("LEFTPADDING", (0, 0), (-1, -1), 9),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                ]
            )
        )
        return table

    def _pdf_table_style(self, header_bg: Any = BLACK) -> TableStyle:
        return TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), header_bg),
                ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8.3),
                ("BACKGROUND", (0, 1), (-1, -1), WHITE),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, SOFTER]),
                ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                ("INNERGRID", (0, 0), (-1, -1), 0.35, RULE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ]
        )

    def _append_pdf_answer(self, story: List[Any], text: str, styles: Dict[str, ParagraphStyle]) -> None:
        lines = text.split("\n")
        paragraph_buffer: List[str] = []
        bullet_items: List[ListItem] = []

        def flush_paragraph() -> None:
            if not paragraph_buffer:
                return
            combined = " ".join(paragraph_buffer).strip()
            paragraph_buffer.clear()
            if combined:
                story.append(Paragraph(self._html(combined), styles["body"]))

        def flush_bullets() -> None:
            if not bullet_items:
                return
            story.append(
                ListFlowable(
                    bullet_items[:],
                    bulletType="bullet",
                    start="circle",
                    leftIndent=14,
                    bulletFontName="Helvetica",
                    bulletFontSize=6,
                )
            )
            bullet_items.clear()
            story.append(Spacer(1, 2))

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                flush_paragraph()
                flush_bullets()
                continue

            if re.match(r"^\s{0,3}#{1,6}\s+", line):
                flush_paragraph()
                flush_bullets()
                story.append(Paragraph(self._html(self._plain_markdown_line(line)), styles["h3"]))
                continue

            if re.match(r"^\s*[-*]\s+", line):
                flush_paragraph()
                item_text = self._plain_markdown_line(line)
                bullet_items.append(ListItem(Paragraph(self._html(item_text), styles["bullet"])))
                continue

            flush_bullets()
            paragraph_buffer.append(line)

        flush_paragraph()
        flush_bullets()

    async def generate_pdf(
        self,
        rfp_data: Dict[str, Any],
        questions: List[Dict[str, Any]],
        answers: List[Dict[str, Any]],
        organization_info: Optional[Dict[str, Any]] = None,
    ) -> BytesIO:
        try:
            output = BytesIO()
            styles = self._pdf_styles()
            title = self._rfp_title(rfp_data)
            org_name = self._org_name(organization_info)
            questions_sorted = self._sorted_questions(questions)
            answer_by_id = self._answer_map(answers)

            doc = BaseDocTemplate(
                output,
                pagesize=A4,
                leftMargin=0.72 * inch,
                rightMargin=0.72 * inch,
                topMargin=0.82 * inch,
                bottomMargin=0.76 * inch,
                title=title,
                author=org_name,
            )
            doc.rfp_title = title

            frame = Frame(
                doc.leftMargin,
                doc.bottomMargin,
                doc.width,
                doc.height,
                leftPadding=0,
                rightPadding=0,
                topPadding=0,
                bottomPadding=0,
                id="content",
            )
            doc.addPageTemplates(
                [
                    PageTemplate(id="Cover", frames=[frame], onPage=self._draw_pdf_cover),
                    PageTemplate(id="Content", frames=[frame], onPage=self._draw_pdf_page),
                ]
            )

            story: List[Any] = []

            # Cover
            story.append(Spacer(1, 2.05 * inch))
            story.append(Paragraph("REQUEST FOR PROPOSAL", styles["cover_kicker"]))
            story.append(Paragraph("Proposal Response", styles["cover_title"]))
            story.append(Paragraph(self._html(title), styles["cover_subtitle"]))
            meta_rows = [
                ["Prepared for", self._text(rfp_data.get("issuer") or rfp_data.get("client"), "RFP Issuing Authority")],
                ["Prepared by", org_name],
                ["RFP Reference", self._text(rfp_data.get("rfp_number") or rfp_data.get("reference_no"), "N/A")],
                ["Submission Date", self._date_text(self._submission_date_value(rfp_data))],
                ["Generated On", self._date_text()],
                ["Requirements", f"{len(questions)} items"],
            ]
            for label, value in self._critical_date_rows(rfp_data):
                if label == "Submission Deadline":
                    continue
                meta_rows.append([label, value])
            story.append(self._pdf_meta_table(meta_rows, doc.width * 0.82))
            story.append(NextPageTemplate("Content"))
            story.append(PageBreak())

            # Executive summary
            answered = sum(1 for q in questions if self._answer_for(q, answer_by_id))
            mandatory = sum(1 for q in questions if "mandatory" in self._text(q.get("priority")).lower())
            story.append(Paragraph("Executive Summary", styles["h1"]))
            story.append(HRFlowable(width="100%", thickness=1.1, color=ACCENT, spaceAfter=10))
            summary = (
                f"This proposal has been prepared in response to <b>{self._html(title)}</b>. "
                f"It addresses <b>{len(questions)}</b> identified requirements, including "
                f"<b>{mandatory}</b> mandatory items. <b>{answered}</b> requirements currently "
                "include a completed response. The document is organized for evaluator readability: "
                "first a compliance snapshot, then a requirements matrix, followed by detailed responses."
            )
            story.append(Paragraph(summary, styles["body"]))
            story.append(Spacer(1, 8))

            snapshot_data = [
                [
                    Paragraph("Requirement Area", styles["small_bold"]),
                    Paragraph("Count", styles["small_bold"]),
                    Paragraph("Status", styles["small_bold"]),
                ]
            ]
            for section, count in sorted(self._section_counts(questions).items()):
                snapshot_data.append(
                    [
                        Paragraph(self._html(section), styles["small"]),
                        Paragraph(str(count), styles["small"]),
                        Paragraph("Addressed", styles["small"]),
                    ]
                )
            if len(snapshot_data) > 1:
                table = Table(
                    snapshot_data,
                    colWidths=[doc.width - 2.3 * inch, 0.75 * inch, 1.55 * inch],
                    repeatRows=1,
                    hAlign="LEFT",
                )
                table.setStyle(self._pdf_table_style(ACCENT_DARK))
                story.append(table)
                story.append(Spacer(1, 14))

            # Matrix
            story.append(Paragraph("Requirements Compliance Matrix", styles["h1"]))
            story.append(HRFlowable(width="100%", thickness=1.1, color=ACCENT, spaceAfter=8))
            matrix_data = [
                [
                    Paragraph("Ref.", styles["small_bold"]),
                    Paragraph("Requirement", styles["small_bold"]),
                    Paragraph("Area", styles["small_bold"]),
                    Paragraph("Priority", styles["small_bold"]),
                    Paragraph("Status", styles["small_bold"]),
                ]
            ]
            for i, question in enumerate(questions_sorted):
                answer = self._answer_for(question, answer_by_id)
                matrix_data.append(
                    [
                        Paragraph(self._html(self._question_no(question, i)), styles["small"]),
                        Paragraph(
                            self._html(question.get("question_text") or "Requirement not provided"), styles["small"]
                        ),
                        Paragraph(self._html(question.get("section_name") or "General"), styles["small"]),
                        Paragraph(self._html(question.get("priority") or "Standard"), styles["small"]),
                        Paragraph("Compliant" if answer else "Pending", styles["small"]),
                    ]
                )
            matrix = Table(
                matrix_data,
                colWidths=[
                    0.55 * inch,
                    doc.width - 3.45 * inch,
                    0.95 * inch,
                    0.95 * inch,
                    1.0 * inch,
                ],
                repeatRows=1,
                hAlign="LEFT",
            )
            matrix.setStyle(self._pdf_table_style(BLACK))
            story.append(matrix)
            story.append(PageBreak())

            # Detailed responses
            story.append(Paragraph("Detailed Responses", styles["h1"]))
            story.append(HRFlowable(width="100%", thickness=1.1, color=ACCENT, spaceAfter=10))

            current_section = None
            for i, question in enumerate(questions_sorted):
                section = self._text(question.get("section_name"), "General")
                if section != current_section:
                    current_section = section
                    story.append(Paragraph(self._html(section), styles["h2"]))

                q_no = self._question_no(question, i)
                priority = self._text(question.get("priority"), "Standard")
                q_text = self._text(question.get("question_text"), "Requirement not provided")

                header_data = [
                    [
                        Paragraph(f"<b>{self._html(q_no)}</b>", styles["small_bold"]),
                        Paragraph(self._html(priority), styles["small_bold"]),
                    ],
                    [Paragraph(self._html(q_text), styles["q_text"]), ""],
                ]
                q_table = Table(
                    header_data,
                    colWidths=[doc.width - 1.25 * inch, 1.25 * inch],
                    hAlign="LEFT",
                )
                q_table.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, 0), ACCENT_DARK),
                            ("BACKGROUND", (0, 1), (-1, 1), SOFTER),
                            ("SPAN", (0, 1), (-1, 1)),
                            ("BOX", (0, 0), (-1, -1), 0.7, RULE),
                            ("LINEBELOW", (0, 0), (-1, 0), 0.7, ACCENT_DARK),
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                            ("TOPPADDING", (0, 0), (-1, -1), 7),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                            ("LEFTPADDING", (0, 0), (-1, -1), 9),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                        ]
                    )
                )
                story.append(KeepTogether([q_table, Spacer(1, 7)]))

                answer = self._answer_for(question, answer_by_id)
                answer_text = self._text(
                    (answer or {}).get("answer_text") or (answer or {}).get("response"),
                    "Response pending.",
                )
                self._append_pdf_answer(story, answer_text, styles)

                meta = self._answer_meta(answer)
                if meta:
                    story.append(Paragraph(self._html(meta), styles["meta"]))

                if i < len(questions_sorted) - 1:
                    story.append(HRFlowable(width="100%", thickness=0.45, color=RULE, spaceBefore=2, spaceAfter=10))

            story.append(PageBreak())
            story.append(Paragraph("Appendix", styles["h1"]))
            story.append(HRFlowable(width="100%", thickness=1.1, color=ACCENT, spaceAfter=10))
            story.append(
                Paragraph(
                    "Additional supporting documentation, certifications, product literature, "
                    "and clarifications can be provided upon request.",
                    styles["body"],
                )
            )

            doc.build(story)
            output.seek(0)
            return output
        except Exception as e:
            raise Exception(f"PDF generation failed: {str(e)}")

    # ---------------------------------------------------------------------
    # CSV/XLSX generation
    # ---------------------------------------------------------------------
    async def generate_csv(
        self,
        rfp_data: Dict[str, Any],
        questions: List[Dict[str, Any]],
        answers: List[Dict[str, Any]],
        organization_info: Optional[Dict[str, Any]] = None,
    ) -> BytesIO:
        try:
            output = BytesIO()
            string_output = StringIO()
            writer = csv.writer(string_output)
            answer_by_id = self._answer_map(answers)

            writer.writerow(["RFP Response Export"])
            writer.writerow(["RFP Title", self._rfp_title(rfp_data)])
            writer.writerow(["RFP Number", self._text(rfp_data.get("rfp_number"), "N/A")])
            writer.writerow(["Export Date", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
            if organization_info:
                writer.writerow(["Organization", self._org_name(organization_info)])
            writer.writerow([])

            writer.writerow(
                [
                    "Question Number",
                    "Question Text",
                    "Section",
                    "Priority",
                    "Answer Text",
                    "Status",
                    "Confidence Score",
                    "Sources",
                ]
            )

            for i, question in enumerate(self._sorted_questions(questions)):
                answer = self._answer_for(question, answer_by_id)
                writer.writerow(
                    [
                        self._question_no(question, i),
                        self._text(question.get("question_text")),
                        self._text(question.get("section_name")),
                        self._text(question.get("priority")),
                        self._text((answer or {}).get("answer_text"), "Answer pending"),
                        self._text((answer or {}).get("status"), "pending"),
                        (answer or {}).get("confidence_score") or (answer or {}).get("confidence") or "",
                        self._source_text((answer or {}).get("sources")),
                    ]
                )

            output.write(string_output.getvalue().encode("utf-8-sig"))
            output.seek(0)
            return output
        except Exception as e:
            raise Exception(f"CSV generation failed: {str(e)}")

    async def generate_xlsx(
        self,
        rfp_data: Dict[str, Any],
        questions: List[Dict[str, Any]],
        answers: List[Dict[str, Any]],
        organization_info: Optional[Dict[str, Any]] = None,
    ) -> BytesIO:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

            output = BytesIO()
            wb = Workbook()
            ws = wb.active
            ws.title = "RFP Response"
            answer_by_id = self._answer_map(answers)

            header_fill = PatternFill(start_color="111827", end_color="111827", fill_type="solid")
            section_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
            header_font = Font(bold=True, color="FFFFFF", size=11)
            title_font = Font(bold=True, size=15, color="111827")
            border = Border(
                left=Side(style="thin", color="D1D5DB"),
                right=Side(style="thin", color="D1D5DB"),
                top=Side(style="thin", color="D1D5DB"),
                bottom=Side(style="thin", color="D1D5DB"),
            )

            row = 1
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
            cell = ws.cell(row=row, column=1)
            cell.value = "RFP Response Export"
            cell.font = title_font
            cell.alignment = Alignment(horizontal="center")
            row += 1

            info_rows = [
                ("RFP Title", self._rfp_title(rfp_data)),
                ("RFP Number", self._text(rfp_data.get("rfp_number"), "N/A")),
                ("Export Date", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            ]
            if organization_info:
                info_rows.append(("Organization", self._org_name(organization_info)))

            for label, value in info_rows:
                ws.cell(row=row, column=1).value = label
                ws.cell(row=row, column=1).font = Font(bold=True)
                ws.cell(row=row, column=2).value = value
                row += 1

            row += 1
            headers = [
                "Question Number",
                "Question Text",
                "Category",
                "Priority",
                "Answer Text",
                "Status",
                "Confidence Score",
                "Sources",
            ]
            for col_num, header in enumerate(headers, 1):
                cell = ws.cell(row=row, column=col_num)
                cell.value = header
                cell.font = header_font
                cell.fill = header_fill if col_num != 1 else section_fill
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell.border = border
            row += 1

            for i, question in enumerate(self._sorted_questions(questions)):
                answer = self._answer_for(question, answer_by_id)
                data_row = [
                    self._question_no(question, i),
                    self._text(question.get("question_text")),
                    self._text(question.get("category")),
                    self._text(question.get("priority")),
                    self._text((answer or {}).get("answer_text"), "Answer pending"),
                    self._text((answer or {}).get("status"), "pending"),
                    (answer or {}).get("confidence_score") or (answer or {}).get("confidence") or "",
                    self._source_text((answer or {}).get("sources")),
                ]
                for col_num, value in enumerate(data_row, 1):
                    cell = ws.cell(row=row, column=col_num)
                    cell.value = value
                    cell.border = border
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
                row += 1

            widths = {
                "A": 15,
                "B": 56,
                "C": 18,
                "D": 14,
                "E": 64,
                "F": 15,
                "G": 18,
                "H": 42,
            }
            for col, width in widths.items():
                ws.column_dimensions[col].width = width
            ws.freeze_panes = "A7"

            wb.save(output)
            output.seek(0)
            return output
        except Exception as e:
            raise Exception(f"Excel generation failed: {str(e)}")

    # ---------------------------------------------------------------------
    # Main export API
    # ---------------------------------------------------------------------
    async def export_rfp_response(
        self,
        rfp_id: str,
        format: str = "docx",
        organization_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            from app.core.database import supabase

            rfp_response = supabase.table("rfps").select("*").eq("id", rfp_id).execute()
            if not rfp_response.data:
                return {"success": False, "error": "RFP not found"}
            rfp_data = rfp_response.data[0]

            questions_response = supabase.table("questions").select("*").eq("rfp_id", rfp_id).execute()
            questions = questions_response.data if questions_response.data else []

            answers = []
            if questions:
                answers_response = supabase.table("answers").select("*").eq("rfp_id", rfp_id).execute()
                answers = answers_response.data if answers_response.data else []

            org_info = None
            if organization_id:
                org_response = supabase.table("organizations").select("*").eq("id", organization_id).execute()
                if org_response.data:
                    org_info = org_response.data[0]

            fmt = format.lower()
            if fmt == "pdf":
                file_output = await self.generate_pdf(rfp_data, questions, answers, org_info)
                filename = f"rfp_response_{rfp_id}.pdf"
                content_type = "application/pdf"
            elif fmt == "csv":
                file_output = await self.generate_csv(rfp_data, questions, answers, org_info)
                filename = f"rfp_response_{rfp_id}.csv"
                content_type = "text/csv"
            elif fmt == "xlsx":
                file_output = await self.generate_xlsx(rfp_data, questions, answers, org_info)
                filename = f"rfp_response_{rfp_id}.xlsx"
                content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            else:
                file_output = await self.generate_docx(rfp_data, questions, answers, org_info)
                filename = f"rfp_response_{rfp_id}.docx"
                content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

            data = file_output.getvalue()
            return {
                "success": True,
                "filename": filename,
                "content_type": content_type,
                "file_data": data,
                "size_bytes": len(data),
            }
        except Exception as e:
            return {"success": False, "error": f"Export failed: {str(e)}"}


export_service = ExportService()
