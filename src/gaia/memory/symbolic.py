"""Symbolic memory graph for facts, relationships, and provenance."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class SymbolicFact:
    subject: str
    predicate: str
    object: str
    confidence: float = 1.0
    metadata: dict[str, Any] = field(default_factory=dict)
    fact_id: str = field(default_factory=lambda: str(uuid4()))
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    owner_id: str | None = None


class EvidenceConflict(ValueError):
    """An existing receipt or the claim it cites would be rewritten."""


@dataclass(frozen=True, slots=True)
class FactEvidence:
    """A caller's citation, not independent verification of its source or claims."""

    owner_id: str
    fact_id: str
    evidence_id: str
    source_ref: str
    excerpt: str
    contradicts_fact_id: str | None = None
    # Retry equality compares the submitted statement, not the server's receipt time.
    recorded_at: datetime = field(default_factory=lambda: datetime.now(UTC), compare=False)

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.fact_id, self.evidence_id, self.source_ref, self.excerpt):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("owner, fact, evidence key, source and excerpt must be nonempty")
        if self.contradicts_fact_id == self.fact_id:
            raise ValueError("a fact cannot contradict itself")

    def replay(self, submitted: FactEvidence) -> FactEvidence:
        if self != submitted:
            raise EvidenceConflict("evidence key already holds a different citation")
        return self


@dataclass(frozen=True, slots=True)
class FactProvenance:
    fact_id: str
    owner_id: str
    supporting: tuple[FactEvidence, ...]
    challenging: tuple[FactEvidence, ...]
    disputed: bool
    validation_state: Literal["unverified"] = "unverified"

    @classmethod
    def from_receipts(
        cls, owner_id: str, fact_id: str, receipts: list[FactEvidence]
    ) -> FactProvenance:
        return cls(
            fact_id=fact_id,
            owner_id=owner_id,
            supporting=tuple(item for item in receipts if item.fact_id == fact_id),
            challenging=tuple(item for item in receipts if item.contradicts_fact_id == fact_id),
            disputed=any(item.contradicts_fact_id is not None for item in receipts),
        )


@dataclass(slots=True)
class SymbolicMemory:
    facts: dict[str, SymbolicFact] = field(default_factory=dict)
    evidence: dict[tuple[str, str], FactEvidence] = field(default_factory=dict)

    def add(self, fact: SymbolicFact) -> SymbolicFact:
        previous = self.facts.get(fact.fact_id)
        if previous is not None and previous != fact:
            if previous.owner_id != fact.owner_id:
                raise EvidenceConflict("cannot reassign a symbolic fact")
            if any(
                fact.fact_id in (item.fact_id, item.contradicts_fact_id)
                for item in self.evidence.values()
            ):
                raise EvidenceConflict("cannot replace a fact referenced by a citation")
        self.facts[fact.fact_id] = fact
        return fact

    def _require_owned_fact(self, owner_id: str, fact_id: str) -> None:
        fact = self.facts.get(fact_id)
        if fact is None or fact.owner_id is None or fact.owner_id != owner_id:
            raise KeyError("fact not found")

    def cite(self, item: FactEvidence) -> FactEvidence:
        self._require_owned_fact(item.owner_id, item.fact_id)
        if item.contradicts_fact_id is not None:
            self._require_owned_fact(item.owner_id, item.contradicts_fact_id)
        key = (item.fact_id, item.evidence_id)
        if previous := self.evidence.get(key):
            return previous.replay(item)
        self.evidence[key] = item
        return item

    def provenance(self, owner_id: str, fact_id: str) -> FactProvenance:
        self._require_owned_fact(owner_id, fact_id)
        receipts = [
            item
            for item in self.evidence.values()
            if item.owner_id == owner_id and fact_id in (item.fact_id, item.contradicts_fact_id)
        ]
        return FactProvenance.from_receipts(owner_id, fact_id, receipts)

    def query(
        self,
        subject: str | None = None,
        predicate: str | None = None,
    ) -> list[SymbolicFact]:
        return [
            fact
            for fact in self.facts.values()
            if (subject is None or fact.subject == subject)
            and (predicate is None or fact.predicate == predicate)
        ]
