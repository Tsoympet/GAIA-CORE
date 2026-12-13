"""Pydantic v2 API schemas shared by GAIA route modules."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from gaia.memory.indexer import SCORE_NOTE, SCORES_CALIBRATED, VECTOR_INDEX


class GaiaSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HealthResponse(GaiaSchema):
    status: Literal["ok"] = "ok"
    service: str = "gaia-core"


class ChatRequest(GaiaSchema):
    message: str = Field(min_length=1)
    session_id: str | None = None
    model_id: str | None = None


class ChatResponse(GaiaSchema):
    message: str
    session_id: str = Field(default_factory=lambda: str(uuid4()))
    model_id: str = ""
    provider: str = "local"
    local_fallback: bool = False
    deterministic: bool = False
    fallback_reason: str | None = None


class CommandResponse(GaiaSchema):
    accepted: bool = True
    detail: str = "accepted"
    data: dict[str, Any] = Field(default_factory=dict)


class MemoryWriteRequest(GaiaSchema):
    content: str
    scope: Literal["project", "user", "session", "timeline"] = "session"
    owner_id: str = "default"


class MemoryRecallRequest(GaiaSchema):
    query: str = Field(min_length=1)
    owner_id: str = "default"
    limit: int = Field(default=5, ge=1, le=20)


class MemoryRecallHit(GaiaSchema):
    record_id: str
    scope: str
    owner_id: str
    content: str
    score: float
    created_at: datetime
    score_calibrated: bool = SCORES_CALIBRATED


class MemoryRecordResponse(GaiaSchema):
    record_id: str
    scope: str
    owner_id: str
    content: str
    created_at: datetime


class ModelRegistrationRequest(GaiaSchema):
    model_id: str
    provider: Literal["ollama", "local", "cloud"] = "ollama"
    capabilities: list[str] = Field(default_factory=lambda: ["chat"])
    context_window: int | None = None
    enabled: bool = True


class SecurityDecisionResponse(GaiaSchema):
    allowed: bool
    reason: str


class PermissionCheckRequest(GaiaSchema):
    permission: str = Field(min_length=1)
    resource: str = "*"
    actor: str = "api"


class MemoryStatusResponse(GaiaSchema):
    scopes: dict[str, int]
    indexed_documents: int
    symbolic_facts: int
    consent_records: dict[str, str]
    pending_deletion_requests: int
    retention_days: int | None
    deletion_requires_review: bool = True
    local_first: bool = True
    fact_store: str = "process"
    fact_store_durable: bool = False
    vector_index: str = VECTOR_INDEX
    scores_calibrated: bool = SCORES_CALIBRATED
    score_note: str = SCORE_NOTE
    durable: bool = False


class SymbolicFactCreate(GaiaSchema):
    subject: str = Field(min_length=1)
    predicate: str = Field(min_length=1)
    object_value: str = Field(min_length=1)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    owner_id: str = "default"


class SymbolicFactResponse(GaiaSchema):
    fact_id: str
    subject: str
    predicate: str
    object_value: str
    confidence: float
    created_at: datetime
    owner_id: str | None = None
    score_calibrated: bool = False


class MemoryConsentRequest(GaiaSchema):
    owner_id: str = Field(min_length=1)


class MemoryDeletionRequestCreate(GaiaSchema):
    owner_id: str = Field(min_length=1)
    scope: Literal["project", "user", "session", "timeline"]
    reason: str = Field(min_length=1)


class MemoryDeletionReviewRequest(GaiaSchema):
    approve: bool


class MemoryDeletionRequestResponse(GaiaSchema):
    request_id: str
    owner_id: str
    scope: str
    reason: str
    status: str
    requested_at: datetime
    reviewed_at: datetime | None = None


class WorkspaceCreateRequest(GaiaSchema):
    workspace_id: UUID | None = None
    name: str = Field(min_length=1)
    description: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkspaceResponse(GaiaSchema):
    workspace_id: str
    name: str
    description: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
