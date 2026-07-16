from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

_VALID_STATUSES = {"ai_drafted", "needs_review", "approved", "pending", "user_written", "ai_draft"}
_VALID_TONES = {"concise", "standard", "detailed", "professional", "formal"}
_VALID_LENGTHS = {"short", "medium", "long"}


class AnswerBase(BaseModel):
    question_id: str = Field(..., min_length=1, max_length=100)
    rfp_id: Optional[str] = Field(None, max_length=100)
    answer_text: Optional[str] = Field(None, max_length=50000)
    status: str = Field("ai_drafted", max_length=30)
    confidence_score: float = Field(0.0, ge=0.0, le=1.0)
    sources: List[Dict[str, Any]] = Field(default_factory=list, max_length=20)
    tone: str = Field("professional", max_length=20)
    length: str = Field("medium", max_length=10)

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        return v if v in _VALID_STATUSES else "ai_drafted"

    @field_validator("tone")
    @classmethod
    def validate_tone(cls, v: str) -> str:
        return v if v in _VALID_TONES else "standard"

    @field_validator("length")
    @classmethod
    def validate_length(cls, v: str) -> str:
        return v if v in _VALID_LENGTHS else "medium"


class AnswerCreate(AnswerBase):
    pass


class AnswerUpdate(BaseModel):
    answer_text: Optional[str] = Field(None, max_length=50000)
    status: Optional[str] = Field(None, max_length=30)
    confidence_score: Optional[float] = Field(None, ge=0.0, le=1.0)
    sources: Optional[List[Dict[str, Any]]] = None
    tone: Optional[str] = Field(None, max_length=20)
    length: Optional[str] = Field(None, max_length=10)


class AnswerInDB(AnswerBase):
    id: str  # Appwrite 20-char string ID
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class Answer(AnswerInDB):
    pass
