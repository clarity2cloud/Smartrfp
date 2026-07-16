from datetime import datetime
from typing import Any, Dict, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

PlanType = Literal["free", "starter", "pro"]


class PlanLimits(BaseModel):
    max_rfps: int = 3
    max_questions_per_rfp: int = 50
    max_kb_documents: int = 5
    max_kb_size_mb: int = 50
    ai_features_enabled: bool = False


class UserBase(BaseModel):
    email: EmailStr
    full_name: Optional[str] = None
    role: str = "contributor"
    organization_id: Optional[UUID] = None
    plan_type: PlanType = "free"
    plan_limits: Optional[PlanLimits] = None


class UserCreate(UserBase):
    password: str


class UserUpdate(BaseModel):
    full_name: Optional[str] = None
    role: Optional[str] = None
    organization_id: Optional[UUID] = None


class UserInDB(UserBase):
    id: UUID
    plan_started_at: Optional[datetime] = None
    plan_expires_at: Optional[datetime] = None
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class UserPlanInfo(BaseModel):
    plan_type: PlanType
    plan_limits: PlanLimits
    plan_started_at: Optional[datetime] = None
    plan_expires_at: Optional[datetime] = None
    usage: Dict[str, Any] = Field(default_factory=dict)

    class Config:
        from_attributes = True


class User(UserInDB):
    pass
