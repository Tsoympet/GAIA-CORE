"""Facade for scoped, symbolic, and vector-backed memory."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from threading import RLock
from typing import Any
from uuid import uuid4

from .indexer import (
    MIN_VECTOR_SCORE,
    SCORE_NOTE,
    SCORES_CALIBRATED,
    SQLITE_SCORE_NOTE,
    SQLITE_VECTOR_INDEX,
    VECTOR_INDEX,
    MemoryIndexer,
)
from .policies import MemoryPolicy
from .retriever import MemoryRetriever
from .scoped import MemoryRecord, MemoryScope, ScopedMemory
from .sqlite_graph import SQLiteFactGraph, StoredDeletion
from .sqlite_index import SQLiteVectorIndex
from .symbolic import FactEvidence, FactProvenance, SymbolicFact, SymbolicMemory
from .vector_store import InMemoryVectorStore, VectorStore


class MemoryConsent(StrEnum):
    """Consent state for owner-scoped memory operations."""

    GRANTED = "granted"
    REVOKED = "revoked"


class DeletionRequestStatus(StrEnum):
    """Review state for memory deletion requests."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"


@dataclass(frozen=True, slots=True)
class MemoryDeletionRequest:
    """Human-reviewable request to delete scoped memory."""

    owner_id: str
    scope: MemoryScope
    reason: str
    request_id: str = field(default_factory=lambda: str(uuid4()))
    status: DeletionRequestStatus = DeletionRequestStatus.PENDING
    requested_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    reviewed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class MemoryStatus:
    """Operational summary for scoped memory readiness."""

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


@dataclass(slots=True)
class MemoryManager:
    """Scoped memory manager with local-first review controls."""

    vector_store: VectorStore = field(default_factory=InMemoryVectorStore)
    symbolic: SymbolicMemory = field(default_factory=SymbolicMemory)
    policy: MemoryPolicy = field(default_factory=MemoryPolicy)
    scoped: dict[MemoryScope, ScopedMemory] = field(default_factory=dict)
    consent: dict[str, MemoryConsent] = field(default_factory=dict)
    deletion_requests: dict[str, MemoryDeletionRequest] = field(
        default_factory=dict
    )
    fact_graph: SQLiteFactGraph | None = None
    _fact_lock: RLock = field(default_factory=RLock, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        for scope in MemoryScope:
            self.scoped.setdefault(scope, ScopedMemory(scope=scope))
        if isinstance(self.vector_store, SQLiteVectorIndex):
            for record in self.vector_store.load_records():
                self.scoped[record.scope].records.setdefault(record.record_id, record)
        if self.fact_graph is not None:
            for fact in self.fact_graph.load_facts():
                self.symbolic.facts.setdefault(fact.fact_id, fact)
            self.consent.update(
                {
                    owner: MemoryConsent(state)
                    for owner, state in self.fact_graph.load_consent().items()
                }
            )
            for stored in self.fact_graph.load_deletions():
                request = _deletion_from_store(stored)
                self.deletion_requests.setdefault(request.request_id, request)

    @property
    def indexer(self) -> MemoryIndexer:
        return MemoryIndexer(self.vector_store, self.policy)

    @property
    def retriever(self) -> MemoryRetriever:
        return MemoryRetriever(self.vector_store)

    def remember(
        self,
        content: str,
        scope: MemoryScope,
        owner_id: str,
        index: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryRecord:
        """Store scoped memory only when owner consent is not revoked."""
        self._require_write_consent(owner_id)
        record_metadata = {"index": index, **(metadata or {})}
        record = self.scoped[scope].add(content, owner_id, record_metadata)
        if isinstance(self.vector_store, SQLiteVectorIndex):
            self.vector_store.save_record(record)
        if index:
            self.indexer.index([record])
        return record

    def grant_consent(self, owner_id: str) -> None:
        """Allow future memory writes for an owner."""
        self._set_consent(owner_id, MemoryConsent.GRANTED)

    def revoke_consent(self, owner_id: str) -> None:
        """Block future memory writes without deleting existing records."""
        self._set_consent(owner_id, MemoryConsent.REVOKED)

    def add_fact(
        self,
        subject: str,
        predicate: str,
        object_value: str,
        confidence: float = 1.0,
        owner_id: str = "default",
    ) -> SymbolicFact:
        """Store a symbolic fact when this owner has not revoked consent.

        ``owner_id`` defaults to ``default``, matching memory writes. A missing
        consent record is allowed. Confidence is not a calibrated probability.
        """
        with self._fact_lock:
            self._require_write_consent(owner_id)
            fact = SymbolicFact(subject, predicate, object_value, confidence, owner_id=owner_id)
            if self.fact_graph is not None:
                self.fact_graph.save_fact(fact)
            return self.symbolic.add(fact)

    def list_facts(self, owner_id: str | None = None) -> list[SymbolicFact]:
        """Return all facts for compatibility, or just those explicitly owned."""
        if self.fact_graph is not None:
            return self.fact_graph.load_facts(owner_id)
        with self._fact_lock:
            return [
                f
                for f in self.symbolic.facts.values()
                if owner_id is None or f.owner_id == owner_id
            ]

    def cite_fact(
        self,
        owner_id: str,
        fact_id: str,
        evidence_id: str,
        source_ref: str,
        excerpt: str,
        contradicts_fact_id: str | None = None,
    ) -> FactEvidence:
        """Record a source supporting this claim, optionally challenging another."""
        with self._fact_lock:
            self._require_write_consent(owner_id)
            item = FactEvidence(
                owner_id, fact_id, evidence_id, source_ref, excerpt, contradicts_fact_id
            )
            if self.fact_graph is not None:
                return self.fact_graph.cite(item)
            return self.symbolic.cite(item)

    def fact_provenance(self, owner_id: str, fact_id: str) -> FactProvenance:
        """Review incoming and outgoing citations without changing the claim."""
        if self.fact_graph is not None:
            return self.fact_graph.provenance(owner_id, fact_id)
        with self._fact_lock:
            return self.symbolic.provenance(owner_id, fact_id)

    def recall(
        self,
        query: str,
        owner_id: str,
        limit: int = 5,
    ) -> list[tuple[MemoryRecord, float]]:
        """Rank retained records for an owner with the local vector index.

        Scores are uncalibrated cosine similarity over hashed n-gram vectors.
        They are not probabilities or confidence.
        """
        if limit < 1:
            raise ValueError("limit must be positive")
        needle = query.strip()
        if not needle:
            raise ValueError("query must not be empty")
        window = max(self.vector_store.count(), 1)
        matches: list[tuple[MemoryRecord, float]] = []
        for result in self.retriever.retrieve(needle, limit=window):
            if result.score < MIN_VECTOR_SCORE:
                continue
            record_id = str(
                result.document.metadata.get("record_id", result.document.document_id)
            )
            found = self._record_by_id(record_id)
            if (
                found is None
                or found.owner_id != owner_id
                or not self.policy.should_keep(found)
            ):
                continue
            matches.append((found, float(result.score)))
            if len(matches) >= limit:
                break
        return matches

    def list_scope(
        self,
        scope: MemoryScope,
        owner_id: str,
    ) -> list[MemoryRecord]:
        """List retained records for a scope and owner."""
        return [
            record
            for record in self.scoped[scope].list_for_owner(owner_id)
            if self.policy.should_keep(record)
        ]

    def export_owner(self, owner_id: str) -> dict[str, list[dict[str, Any]]]:
        """Export all retained records for an owner grouped by scope."""
        exported: dict[str, list[dict[str, Any]]] = {}
        for scope in MemoryScope:
            exported[scope.value] = [
                {
                    "record_id": record.record_id,
                    "content": record.content,
                    "metadata": record.metadata,
                    "created_at": record.created_at.isoformat(),
                }
                for record in self.list_scope(scope, owner_id)
            ]
        return exported

    def request_deletion(
        self,
        owner_id: str,
        scope: MemoryScope,
        reason: str,
    ) -> MemoryDeletionRequest:
        """Create a deletion request; actual deletion requires approval."""
        request = MemoryDeletionRequest(
            owner_id=owner_id,
            scope=scope,
            reason=reason,
        )
        self.deletion_requests[request.request_id] = request
        self._persist_deletion(request)
        return request

    def review_deletion_request(
        self,
        request_id: str,
        approve: bool,
    ) -> MemoryDeletionRequest:
        """Review a deletion request and apply approved scope deletion."""
        request = self.deletion_requests[request_id]
        status = (
            DeletionRequestStatus.APPROVED
            if approve
            else DeletionRequestStatus.DENIED
        )
        reviewed = MemoryDeletionRequest(
            owner_id=request.owner_id,
            scope=request.scope,
            reason=request.reason,
            request_id=request.request_id,
            status=status,
            requested_at=request.requested_at,
            reviewed_at=datetime.now(UTC),
        )
        self.deletion_requests[request_id] = reviewed
        self._persist_deletion(reviewed)
        if approve:
            self._delete_scope_for_owner(request.scope, request.owner_id)
        return reviewed

    def status(self) -> MemoryStatus:
        """Return memory subsystem readiness and record counts."""
        pending = sum(
            1
            for request in self.deletion_requests.values()
            if request.status == DeletionRequestStatus.PENDING
        )
        durable_vectors = isinstance(self.vector_store, SQLiteVectorIndex)
        with self._fact_lock:
            consent = {owner: state.value for owner, state in self.consent.items()}
            if self.fact_graph is not None:
                consent.update(self.fact_graph.load_consent())
                fact_count = self.fact_graph.fact_count()
            else:
                fact_count = len(self.symbolic.facts)
        return MemoryStatus(
            scopes={
                scope.value: len(memory.records)
                for scope, memory in self.scoped.items()
            },
            indexed_documents=self.vector_store.count(),
            symbolic_facts=fact_count,
            consent_records=consent,
            pending_deletion_requests=pending,
            retention_days=self.policy.retention_days,
            fact_store="sqlite-facts" if self.fact_graph is not None else "process",
            fact_store_durable=self.fact_graph is not None,
            vector_index=SQLITE_VECTOR_INDEX if durable_vectors else VECTOR_INDEX,
            score_note=SQLITE_SCORE_NOTE if durable_vectors else SCORE_NOTE,
            durable=durable_vectors,
        )

    def _require_write_consent(self, owner_id: str) -> None:
        """Refuse a write when this owner has revoked consent."""
        persisted = self.fact_graph.owner_consent(owner_id) if self.fact_graph else None
        if (persisted or self.consent.get(owner_id)) == MemoryConsent.REVOKED:
            raise PermissionError(f"memory consent revoked for owner: {owner_id}")

    def _set_consent(self, owner_id: str, state: MemoryConsent) -> None:
        with self._fact_lock:
            if self.fact_graph is not None:
                self.fact_graph.save_consent(owner_id, state.value)
            self.consent[owner_id] = state

    def _persist_deletion(self, request: MemoryDeletionRequest) -> None:
        if self.fact_graph is None:
            return
        self.fact_graph.save_deletion(
            StoredDeletion(
                request_id=request.request_id,
                owner_id=request.owner_id,
                scope=request.scope.value,
                reason=request.reason,
                status=request.status.value,
                requested_at=request.requested_at,
                reviewed_at=request.reviewed_at,
            )
        )

    def _record_by_id(self, record_id: str) -> MemoryRecord | None:
        for memory in self.scoped.values():
            record = memory.records.get(record_id)
            if record is not None:
                return record
        return None

    def _delete_scope_for_owner(
        self,
        scope: MemoryScope,
        owner_id: str,
    ) -> None:
        scoped_memory = self.scoped[scope]
        record_ids = [
            record_id
            for record_id, record in scoped_memory.records.items()
            if record.owner_id == owner_id
        ]
        for record_id in record_ids:
            scoped_memory.records.pop(record_id, None)
        self.vector_store.delete(record_ids)


def _deletion_from_store(stored: StoredDeletion) -> MemoryDeletionRequest:
    return MemoryDeletionRequest(
        owner_id=stored.owner_id,
        scope=MemoryScope(stored.scope),
        reason=stored.reason,
        request_id=stored.request_id,
        status=DeletionRequestStatus(stored.status),
        requested_at=stored.requested_at,
        reviewed_at=stored.reviewed_at,
    )
