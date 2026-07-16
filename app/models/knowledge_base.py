from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class KnowledgeBaseDocumentBase(BaseModel):
    # str instead of UUID — Appwrite IDs are 20-char strings, not UUIDs
    organization_id: str
    title: str
    file_url: str
    file_type: str
    version: int = 1
    metadata: Dict[str, Any] = Field(default_factory=dict)


class KnowledgeBaseDocumentCreate(KnowledgeBaseDocumentBase):
    uploaded_by: str


class KnowledgeBaseDocumentInDB(KnowledgeBaseDocumentBase):
    id: str  # Appwrite 20-char string ID
    uploaded_by: str
    uploaded_at: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        from_attributes = True


class KnowledgeBaseDocument(KnowledgeBaseDocumentInDB):
    pass


class KnowledgeBaseChunkBase(BaseModel):
    document_id: str
    chunk_text: str
    chunk_index: int
    embedding: Optional[List[float]] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class KnowledgeBaseChunkInDB(KnowledgeBaseChunkBase):
    id: str  # Appwrite 20-char string ID

    class Config:
        from_attributes = True
