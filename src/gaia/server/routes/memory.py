"""Memory review and scoped memory API routes."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field

from gaia.memory import MemoryDeletionRequest, MemoryScope
from gaia.memory.symbolic import EvidenceConflict, FactEvidence, FactProvenance, SymbolicFact
from gaia.server.deps import GaiaServices, get_services
from gaia.server.schemas import (
    CommandResponse,
    GaiaSchema,
    MemoryConsentRequest,
    MemoryDeletionRequestCreate,
    MemoryDeletionRequestResponse,
    MemoryDeletionReviewRequest,
    MemoryRecallHit,
    MemoryRecallRequest,
    MemoryRecordResponse,
    MemoryStatusResponse,
    MemoryWriteRequest,
    SymbolicFactCreate,
    SymbolicFactResponse,
)

router = APIRouter(prefix="/memory", tags=["memory"])
ServicesDep = Annotated[GaiaServices, Depends(get_services)]
ScopeQuery = Annotated[
    str | None,
    Query(description="Optional memory scope: project, user, session, or timeline"),
]


class FactCitationRequest(GaiaSchema):
    owner_id: str = Field(min_length=1)
    evidence_id: str = Field(min_length=1)
    source_ref: str = Field(min_length=1)
    excerpt: str = Field(min_length=1)
    contradicts_fact_id: str | None = Field(default=None, min_length=1)


@router.get("/status", response_model=MemoryStatusResponse)
async def memory_status(services: ServicesDep) -> MemoryStatusResponse:
    """Return scoped memory status for review surfaces."""
    return MemoryStatusResponse(**asdict(services.memory.status()))


@router.post("", response_model=MemoryRecordResponse)
async def remember(request: MemoryWriteRequest, services: ServicesDep) -> MemoryRecordResponse:
    """Write scoped memory when owner consent allows it."""
    try:
        record = services.memory.remember(
            request.content,
            MemoryScope(request.scope),
            request.owner_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return MemoryRecordResponse(
        record_id=record.record_id,
        scope=record.scope.value,
        owner_id=record.owner_id,
        content=record.content,
        created_at=record.created_at,
    )


@router.post("/recall", response_model=list[MemoryRecallHit])
async def recall_memory(
    request: MemoryRecallRequest,
    services: ServicesDep,
) -> list[MemoryRecallHit]:
    """Recall retained memory for an owner."""
    try:
        matches = services.memory.recall(request.query, request.owner_id, request.limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return [
        MemoryRecallHit(
            record_id=record.record_id,
            scope=record.scope.value,
            owner_id=record.owner_id,
            content=record.content,
            score=score,
            created_at=record.created_at,
        )
        for record, score in matches
    ]


@router.get("/facts", response_model=list[SymbolicFactResponse])
async def list_facts(
    services: ServicesDep, owner_id: str | None = None
) -> list[SymbolicFactResponse]:
    """List facts, optionally by owner. Confidence is not a calibrated probability."""
    return [_fact_response(fact) for fact in services.memory.list_facts(owner_id)]


@router.post("/facts", response_model=SymbolicFactResponse)
async def add_fact(
    request: SymbolicFactCreate,
    services: ServicesDep,
) -> SymbolicFactResponse:
    """Add a symbolic fact for an owner. Revoked consent refuses the write."""
    try:
        fact = services.memory.add_fact(
            request.subject,
            request.predicate,
            request.object_value,
            request.confidence,
            owner_id=request.owner_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return _fact_response(fact)


@router.post("/facts/{fact_id}/evidence")
async def cite_fact(
    fact_id: str, request: FactCitationRequest, services: ServicesDep
) -> FactEvidence:
    """Add an immutable caller-supplied citation. Retry with the same key and payload."""
    try:
        return services.memory.cite_fact(
            request.owner_id,
            fact_id,
            request.evidence_id,
            request.source_ref,
            request.excerpt,
            request.contradicts_fact_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="fact not found") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except EvidenceConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/facts/{fact_id}/provenance")
async def fact_provenance(fact_id: str, owner_id: str, services: ServicesDep) -> FactProvenance:
    """Review citations supporting or explicitly challenging a fact; neither verifies it."""
    try:
        return services.memory.fact_provenance(owner_id, fact_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="fact not found") from exc


@router.get("/review", response_model=list[MemoryRecordResponse])
async def review_memory(
    owner_id: str,
    services: ServicesDep,
    scope: ScopeQuery = None,
) -> list[MemoryRecordResponse]:
    """List retained records for user-facing memory review."""
    try:
        scopes = [MemoryScope(scope)] if scope else list(MemoryScope)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid memory scope") from exc
    records = [
        record
        for memory_scope in scopes
        for record in services.memory.list_scope(memory_scope, owner_id)
    ]
    return [
        MemoryRecordResponse(
            record_id=record.record_id,
            scope=record.scope.value,
            owner_id=record.owner_id,
            content=record.content,
            created_at=record.created_at,
        )
        for record in records
    ]


@router.get("/export/{owner_id}")
async def export_memory(owner_id: str, services: ServicesDep) -> dict[str, Any]:
    """Export retained memory for an owner grouped by scope."""
    return {"owner_id": owner_id, "scopes": services.memory.export_owner(owner_id)}


@router.post("/consent/grant", response_model=CommandResponse)
async def grant_memory_consent(
    request: MemoryConsentRequest,
    services: ServicesDep,
) -> CommandResponse:
    """Grant future memory writes for an owner."""
    services.memory.grant_consent(request.owner_id)
    return CommandResponse(detail="memory consent granted", data={"owner_id": request.owner_id})


@router.post("/consent/revoke", response_model=CommandResponse)
async def revoke_memory_consent(
    request: MemoryConsentRequest,
    services: ServicesDep,
) -> CommandResponse:
    """Revoke future memory writes for an owner without deleting records."""
    services.memory.revoke_consent(request.owner_id)
    return CommandResponse(detail="memory consent revoked", data={"owner_id": request.owner_id})


@router.post("/deletion-requests", response_model=MemoryDeletionRequestResponse)
async def request_memory_deletion(
    request: MemoryDeletionRequestCreate,
    services: ServicesDep,
) -> MemoryDeletionRequestResponse:
    """Create a human-reviewable memory deletion request."""
    deletion_request = services.memory.request_deletion(
        request.owner_id,
        MemoryScope(request.scope),
        request.reason,
    )
    return _deletion_response(deletion_request)


@router.post(
    "/deletion-requests/{request_id}/review",
    response_model=MemoryDeletionRequestResponse,
)
async def review_memory_deletion(
    request_id: str,
    request: MemoryDeletionReviewRequest,
    services: ServicesDep,
) -> MemoryDeletionRequestResponse:
    """Approve or deny a memory deletion request."""
    try:
        deletion_request = services.memory.review_deletion_request(request_id, request.approve)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="deletion request not found") from exc
    return _deletion_response(deletion_request)


def _fact_response(fact: SymbolicFact) -> SymbolicFactResponse:
    return SymbolicFactResponse(
        fact_id=fact.fact_id,
        subject=fact.subject,
        predicate=fact.predicate,
        object_value=fact.object,
        confidence=fact.confidence,
        created_at=fact.created_at,
        owner_id=fact.owner_id,
        score_calibrated=False,
    )


def _deletion_response(request: MemoryDeletionRequest) -> MemoryDeletionRequestResponse:
    return MemoryDeletionRequestResponse(
        request_id=request.request_id,
        owner_id=request.owner_id,
        scope=request.scope.value,
        reason=request.reason,
        status=request.status.value,
        requested_at=request.requested_at,
        reviewed_at=request.reviewed_at,
    )
