from datetime import datetime
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

QuestionStatus = Literal[
    "new",
    "ready",
    "in_progress",
    "ready_for_test",
    "done",
    "pending",
    "answered",
    "approved",
    "needs_review",
    "ai_draft",
    "ai_drafted",
]

_VALID_PRIORITIES = {"mandatory", "important", "optional"}


class QuestionBase(BaseModel):
    rfp_id: str = Field(..., min_length=1, max_length=100)
    question_text: str = Field(..., min_length=5, max_length=2000)
    question_number: Optional[str] = Field(None, max_length=20)
    priority: str = Field("mandatory", max_length=20)
    order: int = Field(0, ge=0, le=10000)
    status: QuestionStatus = "new"
    # Enhanced metadata tracking source location in RFP
    section_name: Optional[str] = Field(
        None, max_length=200, description="RFP section title where this question was found"
    )
    source_file_name: Optional[str] = Field(
        None, max_length=200, description="Original PDF filename this question came from"
    )
    source_page_number: Optional[int] = Field(None, ge=1, description="Page number in the original PDF")
    extracted_metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("priority")
    @classmethod
    def validate_priority(cls, v: str) -> str:
        v = v.strip().lower()
        return v if v in _VALID_PRIORITIES else "mandatory"


class QuestionCreate(BaseModel):
    question_text: str = Field(..., min_length=5, max_length=2000)
    question_number: Optional[str] = Field(None, max_length=20)
    priority: str = Field("mandatory", max_length=20)
    order: int = Field(0, ge=0, le=10000)
    status: QuestionStatus = "new"
    section_name: Optional[str] = Field(None, max_length=200)
    source_file_name: Optional[str] = Field(None, max_length=200)
    source_page_number: Optional[int] = Field(None, ge=1)
    extracted_metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("priority")
    @classmethod
    def validate_priority(cls, v: str) -> str:
        v = v.strip().lower()
        return v if v in _VALID_PRIORITIES else "mandatory"


class QuestionUpdate(BaseModel):
    question_text: Optional[str] = Field(None, min_length=5, max_length=2000)
    priority: Optional[str] = Field(None, max_length=20)
    order: Optional[int] = Field(None, ge=0, le=10000)
    status: Optional[str] = None
    section_name: Optional[str] = Field(None, max_length=200)
    source_file_name: Optional[str] = Field(None, max_length=200)
    source_page_number: Optional[int] = Field(None, ge=1)
    extracted_metadata: Optional[Dict[str, Any]] = None


class QuestionInDB(QuestionBase):
    id: str  # Appwrite 20-char string ID
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class QuestionListResponse(BaseModel):
    """Response model for question list API — excludes internal fields."""

    id: str
    rfp_id: str
    question_number: Optional[str] = None
    question_text: str
    priority: str
    section_name: Optional[str] = None
    source_file_name: Optional[str] = None
    source_page_number: Optional[int] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    extracted_metadata: Dict[str, Any] = {}
    answer: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(from_attributes=True)


class Question(QuestionInDB):
    answer: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(from_attributes=True, extra="ignore")
