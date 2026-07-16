from datetime import datetime
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

RFPStatus = Literal[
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
    "error",
]


class CriticalDates(BaseModel):
    submission_deadline: Optional[str] = None
    bid_opening: Optional[str] = None
    project_start: Optional[str] = None
    project_end: Optional[str] = None


class RFPBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    description: Optional[str] = Field(None, max_length=5000)
    status: str = "new"
    organization_id: str = Field(..., min_length=1, max_length=100)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    # Enhanced metadata for Indian RFP compliance (12 key details)
    issuing_authority: Optional[str] = Field(None, max_length=300, description="Ministry/PSU name issuing the RFP")
    rfp_number: Optional[str] = Field(None, max_length=100, description="Official RFP reference number")
    submission_deadline: Optional[str] = Field(
        None, description="ISO 8601 datetime for submission deadline (includes time)"
    )
    bid_opening_date: Optional[str] = Field(None, description="ISO 8601 datetime for bid opening")
    pre_bid_meeting_date: Optional[str] = Field(None, description="ISO 8601 datetime for pre-bid meeting")
    project_start_date: Optional[str] = Field(None, description="ISO 8601 project start date")
    project_end_date: Optional[str] = Field(None, description="ISO 8601 project end date")

    # Financial and compliance details
    earnest_money_deposit: Optional[str] = Field(
        None, max_length=200, description="EMD amount and currency (e.g., '₹5,00,000')"
    )
    performance_bank_guarantee: Optional[str] = Field(None, max_length=200, description="PBG percentage/amount")
    bid_validity_days: Optional[int] = Field(
        None, ge=30, le=360, description="Bid validity in days (typically 100-180)"
    )

    # Contact and organizational details
    contact_details: Optional[Dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Contact info: {'issuing_authority': '...', 'contact_person': '...', "
            "'email': '...', 'phone': '...', 'address': '...'}"
        ),
    )

    # Eligibility and evaluation
    pre_qualification_criteria: Optional[Dict[str, Any]] = Field(
        default_factory=dict,
        description="GSTIN, PAN, min-turnover, years of experience, blacklisting declaration, etc.",
    )
    technical_evaluation_criteria: Optional[Dict[str, Any]] = Field(
        default_factory=dict, description="Technical evaluation weightage, criteria, and scoring methodology"
    )

    # Submission format
    submission_format: Optional[str] = Field(
        None, max_length=100, description="'single-envelope' or 'two-envelope' (technical + financial)"
    )

    # Compliance requirements
    make_in_india_applicable: Optional[bool] = Field(
        None, description="Is Make in India / Local Content Certificate required?"
    )
    msme_applicable: Optional[bool] = Field(None, description="Is MSME / Udyam registration required?")

    # Payment and legal terms
    payment_terms: Optional[str] = Field(
        None, max_length=500, description="Payment schedule, GST treatment, TDS applicable, etc."
    )
    sla_terms: Optional[str] = Field(
        None, max_length=500, description="Service Level Agreement, liquidated damages, penalties"
    )
    dispute_resolution: Optional[str] = Field(
        None, max_length=500, description="Arbitration clause, jurisdiction (usually Delhi/Mumbai)"
    )

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("title cannot be blank")
        return v.strip()


class RFPCreate(RFPBase):
    original_file_url: Optional[str] = Field(None, max_length=2000)
    created_by: Optional[str] = Field(None, max_length=100)


class RFPUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=500)
    description: Optional[str] = Field(None, max_length=5000)
    status: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    # Enhanced metadata fields
    issuing_authority: Optional[str] = Field(None, max_length=300)
    rfp_number: Optional[str] = Field(None, max_length=100)
    submission_deadline: Optional[str] = None
    bid_opening_date: Optional[str] = None
    pre_bid_meeting_date: Optional[str] = None
    project_start_date: Optional[str] = None
    project_end_date: Optional[str] = None
    earnest_money_deposit: Optional[str] = Field(None, max_length=200)
    performance_bank_guarantee: Optional[str] = Field(None, max_length=200)
    bid_validity_days: Optional[int] = Field(None, ge=30, le=360)
    contact_details: Optional[Dict[str, Any]] = None
    pre_qualification_criteria: Optional[Dict[str, Any]] = None
    technical_evaluation_criteria: Optional[Dict[str, Any]] = None
    submission_format: Optional[str] = Field(None, max_length=100)
    make_in_india_applicable: Optional[bool] = None
    msme_applicable: Optional[bool] = None
    payment_terms: Optional[str] = Field(None, max_length=500)
    sla_terms: Optional[str] = Field(None, max_length=500)
    dispute_resolution: Optional[str] = Field(None, max_length=500)


class RFPInDB(RFPBase):
    """RFP with database metadata — fields are Optional as Appwrite may omit them."""

    id: str  # Appwrite 20-char string ID
    original_file_url: Optional[str] = None
    created_by: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class RFP(RFPInDB):
    pass
