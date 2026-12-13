"""Durable Memory Organism over the local evidence ledger.

Promotion is explicit:

raw evidence → episodic record → candidate abstraction → validation → approved
long-term knowledge.

Simulation records and untrusted instruction-like text cannot become approved
factual knowledge. Approval never changes security policy.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from gaia.continuity.records import Checkpoint
from gaia.continuity.store import ContinuityStore
from gaia.evidence.codec import canonical_json, sha256_text
from gaia.evidence.ledger import EvidenceLedger
from gaia.organism.binding import (
    CHECKPOINT_ORIGIN,
    CHECKPOINT_PRODUCER,
    checkpoint_evidence_content,
)
from gaia.organism.guards import (
    UNTRUSTED_SOURCES,
    looks_like_untrusted_instruction,
    redact_assignments,
)
from gaia.organism.retrieval import (
    RankedDocument,
    RetrievalMode,
    ScoreComponents,
    char_ngrams,
    query_index_keys,
    rank_documents,
    tokenize,
)
from gaia.security.field_cipher import (
    DataKeyError,
    FieldCipher,
    open_field,
    seal_field,
    seal_if_plain,
)

SCHEMA_VERSION = 3

ORGANISM_SQL = """
CREATE TABLE IF NOT EXISTS organism_schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS organism_memories (
    memory_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    status TEXT NOT NULL,
    content TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    project_id TEXT,
    confidence REAL NOT NULL,
    confidence_basis TEXT NOT NULL,
    sensitivity TEXT NOT NULL,
    approved_knowledge INTEGER NOT NULL,
    policy_effect TEXT NOT NULL,
    untrusted_instruction INTEGER NOT NULL,
    source_evidence_json TEXT NOT NULL,
    source_memory_json TEXT NOT NULL,
    parent_memory_id TEXT,
    valid_until TEXT,
    event_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS organism_events (
    event_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS organism_contradictions (
    contradiction_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    other_memory_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS organism_retrieval_docs (
    memory_id TEXT PRIMARY KEY,
    content_sha256 TEXT NOT NULL,
    token_count INTEGER NOT NULL,
    ngram_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS organism_term_postings (
    term TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    frequency INTEGER NOT NULL,
    PRIMARY KEY (term, memory_id)
);
CREATE TABLE IF NOT EXISTS organism_ngram_postings (
    ngram TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    frequency INTEGER NOT NULL,
    PRIMARY KEY (ngram, memory_id)
);
CREATE INDEX IF NOT EXISTS organism_term_postings_memory
    ON organism_term_postings(memory_id);
CREATE INDEX IF NOT EXISTS organism_ngram_postings_memory
    ON organism_ngram_postings(memory_id);
"""

DROP_ORGANISM_V1 = """
DROP TABLE IF EXISTS organism_ngram_postings;
DROP TABLE IF EXISTS organism_term_postings;
DROP TABLE IF EXISTS organism_retrieval_docs;
DROP TABLE IF EXISTS organism_contradictions;
DROP TABLE IF EXISTS organism_events;
DROP TABLE IF EXISTS organism_memories;
"""

DROP_ORGANISM_V3 = """
DROP TABLE IF EXISTS organism_ngram_postings;
DROP TABLE IF EXISTS organism_term_postings;
DROP TABLE IF EXISTS organism_retrieval_docs;
"""


class MemoryCategory(StrEnum):
    """Distinct memory classes. They are not interchangeable."""

    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"
    CORRECTION = "correction"
    PROJECT = "project"
    SIMULATION = "simulation"
    AUTOBIOGRAPHICAL = "autobiographical"
    TIMELINE = "timeline"
    IDENTITY = "identity"
    PREFERENCE = "preference"


class MemoryStatus(StrEnum):
    """Lifecycle state for one organism memory."""

    RECORDED = "recorded"
    CANDIDATE = "candidate"
    VALIDATED = "validated"
    APPROVED = "approved"
    REJECTED = "rejected"
    CONTRADICTED = "contradicted"
    DELETED = "deleted"


class PromotionError(ValueError):
    """Raised when a memory transition is not allowed."""


_EPISODIC_CLASS: frozenset[MemoryCategory] = frozenset(
    {
        MemoryCategory.EPISODIC,
        MemoryCategory.WORKING,
        MemoryCategory.AUTOBIOGRAPHICAL,
        MemoryCategory.PROJECT,
        MemoryCategory.SIMULATION,
        MemoryCategory.TIMELINE,
    }
)
_LONG_TERM: frozenset[MemoryCategory] = frozenset(
    {
        MemoryCategory.SEMANTIC,
        MemoryCategory.PROCEDURAL,
        MemoryCategory.PROJECT,
        MemoryCategory.SIMULATION,
        MemoryCategory.IDENTITY,
        MemoryCategory.PREFERENCE,
    }
)
_NON_FACTUAL: frozenset[MemoryCategory] = frozenset(
    {
        MemoryCategory.SIMULATION,
        MemoryCategory.IDENTITY,
        MemoryCategory.PREFERENCE,
    }
)
_OBSERVATIONS: frozenset[MemoryCategory] = frozenset(
    {
        MemoryCategory.EPISODIC,
        MemoryCategory.WORKING,
        MemoryCategory.AUTOBIOGRAPHICAL,
        MemoryCategory.PROJECT,
        MemoryCategory.TIMELINE,
    }
)


class OrganismMemory(BaseModel):
    """One persisted organism memory."""

    memory_id: str
    category: MemoryCategory
    status: MemoryStatus
    content: str | None
    content_sha256: str
    owner_id: str
    project_id: str | None = None
    confidence: float
    confidence_basis: str
    sensitivity: str
    approved_knowledge: bool = False
    policy_effect: str = "none"
    untrusted_instruction: bool = False
    source_evidence_ids: list[str] = Field(default_factory=list)
    source_memory_ids: list[str] = Field(default_factory=list)
    parent_memory_id: str | None = None
    valid_until: datetime | None = None
    event_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @property
    def effective_status(self) -> str:
        """Return stale when a validity instant has passed."""
        if (
            self.status not in {MemoryStatus.DELETED, MemoryStatus.REJECTED}
            and self.valid_until is not None
            and self.valid_until <= datetime.now(UTC)
        ):
            return "stale"
        return self.status.value


class RetrievalHit(BaseModel):
    """One ranked memory returned by local retrieval."""

    memory: OrganismMemory
    score: float
    effective_status: str
    ranker: RetrievalMode = RetrievalMode.HYBRID
    components: ScoreComponents | None = None


class MemoryOrganism:
    """Local durable memory organism and its evidence ledger."""

    def __init__(self, db_path: Path | str, *, cipher: FieldCipher | None = None) -> None:
        self.db_path = Path(db_path)
        self.cipher = cipher
        self.evidence = EvidenceLedger(self.db_path, cipher=cipher)
        self.continuity_bound = False
        self.migrate()
        if cipher is not None:
            self.reseal_plaintext()

    def migrate(self) -> int:
        """Apply the organism schema."""
        with self._transaction() as connection:
            _execute_sql_script(connection, ORGANISM_SQL)
            row = connection.execute(
                "SELECT MAX(version) AS version FROM organism_schema_migrations"
            ).fetchone()
            current = 0 if row is None or row["version"] is None else int(row["version"])
            if current < 1:
                connection.execute(
                    """
                    INSERT INTO organism_schema_migrations (version, name, applied_at)
                    VALUES (1, 'organism_initial', ?)
                    """,
                    (_now().isoformat(),),
                )
                current = 1
            if current < 2:
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(organism_memories)"
                    ).fetchall()
                }
                if "event_at" not in columns:
                    connection.execute(
                        "ALTER TABLE organism_memories ADD COLUMN event_at TEXT"
                    )
                connection.execute(
                    """
                    INSERT INTO organism_schema_migrations (version, name, applied_at)
                    VALUES (2, 'timeline_event_at', ?)
                    """,
                    (_now().isoformat(),),
                )
                current = 2
            if current < 3:
                _execute_sql_script(connection, ORGANISM_SQL)
                for row in connection.execute(
                    """
                    SELECT memory_id, content, content_sha256, status
                    FROM organism_memories
                    """
                ).fetchall():
                    if str(row["status"]) == MemoryStatus.DELETED.value:
                        _drop_retrieval_index(connection, str(row["memory_id"]))
                        continue
                    try:
                        plaintext = open_field(self.cipher, str(row["content"]))
                    except DataKeyError:
                        continue
                    _upsert_retrieval_index(
                        connection,
                        str(row["memory_id"]),
                        plaintext,
                        str(row["content_sha256"]),
                    )
                connection.execute(
                    """
                    INSERT INTO organism_schema_migrations (version, name, applied_at)
                    VALUES (3, 'hybrid_retrieval_index', ?)
                    """,
                    (_now().isoformat(),),
                )
                current = 3
            if current > SCHEMA_VERSION:
                raise PromotionError(
                    f"organism schema {current} is newer than this build ({SCHEMA_VERSION})"
                )
            return current

    def reseal_plaintext(self) -> int:
        """Encrypt plaintext memory text in place. Content digests stay plaintext hashes."""
        if self.cipher is None:
            return 0
        changed = 0
        with self._transaction() as connection:
            rows = connection.execute(
                "SELECT memory_id, content FROM organism_memories"
            ).fetchall()
            for row in rows:
                sealed = seal_if_plain(self.cipher, str(row["content"]))
                if sealed is None:
                    continue
                connection.execute(
                    "UPDATE organism_memories SET content = ? WHERE memory_id = ?",
                    (sealed, str(row["memory_id"])),
                )
                changed += 1
        return changed

    def rollback_schema(self, target: int, *, force: bool = False) -> int:
        """Drop organism tables back to version 0 when forced.

        Evidence headers and continuity tables in the same file are kept.
        """
        if target < 0 or target > SCHEMA_VERSION:
            raise ValueError(f"unsupported organism schema target: {target}")
        self.migrate()
        with self._transaction() as connection:
            current = _organism_schema_version(connection)
            if target > current:
                raise ValueError("schema rollback target is newer than the applied version")
            if target == current:
                return current
            count_row = connection.execute(
                "SELECT COUNT(*) AS count FROM organism_memories"
            ).fetchone()
            memory_count = 0 if count_row is None else int(count_row["count"])
            if memory_count and not force:
                raise PromotionError(
                    "schema rollback would drop organism memories; pass force=True"
                )
            if target == 0 and current >= 1:
                _execute_sql_script(connection, DROP_ORGANISM_V1)
                connection.execute("DELETE FROM organism_schema_migrations WHERE version >= 1")
            else:
                if target < 3 and current >= 3:
                    _execute_sql_script(connection, DROP_ORGANISM_V3)
                    connection.execute(
                        "DELETE FROM organism_schema_migrations WHERE version >= 3"
                    )
                if target < 2 and current >= 2:
                    columns = {
                        str(row[1])
                        for row in connection.execute(
                            "PRAGMA table_info(organism_memories)"
                        ).fetchall()
                    }
                    if "event_at" in columns:
                        connection.execute(
                            "ALTER TABLE organism_memories DROP COLUMN event_at"
                        )
                    connection.execute(
                        "DELETE FROM organism_schema_migrations WHERE version >= 2"
                    )
            return _organism_schema_version(connection)

    def record_episodic(
        self,
        evidence_id: str,
        *,
        owner_id: str,
        category: MemoryCategory = MemoryCategory.EPISODIC,
        project_id: str | None = None,
        sensitivity: str = "internal",
        valid_until: datetime | None = None,
        event_at: datetime | None = None,
        confidence: float = 1.0,
    ) -> OrganismMemory:
        """Bind a memory to raw evidence without replacing that evidence."""
        evidence = self.evidence.get(evidence_id)
        if evidence is None or evidence.content_text is None:
            raise PromotionError(f"evidence is missing or purged: {evidence_id}")
        if category not in _EPISODIC_CLASS:
            raise PromotionError("direct records must start as episodic-class memories")
        if category is MemoryCategory.TIMELINE and event_at is None:
            raise PromotionError("timeline records require event_at")
        if category is not MemoryCategory.TIMELINE and event_at is not None:
            raise PromotionError("event_at is only stored on timeline records")
        untrusted = evidence.source in UNTRUSTED_SOURCES and looks_like_untrusted_instruction(
            evidence.content_text
        )
        return self._insert(
            category=category,
            status=MemoryStatus.RECORDED,
            content=evidence.content_text,
            owner_id=owner_id,
            project_id=project_id,
            confidence=confidence,
            confidence_basis="evidence",
            sensitivity=sensitivity,
            approved_knowledge=False,
            untrusted_instruction=untrusted,
            source_evidence_ids=[evidence_id],
            source_memory_ids=[],
            parent_memory_id=None,
            valid_until=valid_until,
            event_at=event_at,
            event_type="recorded",
            event_detail={"evidence_id": evidence_id},
        )

    def record_kernel_outcome(
        self,
        *,
        objective: str,
        answer: str,
        status: str,
        session_id: str,
        execution_id: str,
        project_id: str | None = None,
    ) -> OrganismMemory:
        """Record a kernel outcome as evidence plus autobiographical memory."""
        body = redact_assignments(
            f"objective: {objective}\nstatus: {status}\nanswer: {answer}"
        )
        evidence = self.evidence.append(
            source="system",
            origin=f"kernel-session:{session_id}",
            content=body,
            producer="cognitive_kernel",
            execution_id=execution_id,
            classification="internal",
        )
        return self.record_episodic(
            evidence.evidence_id,
            owner_id=session_id,
            category=MemoryCategory.AUTOBIOGRAPHICAL,
            project_id=project_id,
        )

    def record_checkpoint_evidence(self, checkpoint: Checkpoint) -> bool:
        """Cite a published checkpoint by digest. Returns whether a row was added.

        The checkpoint payload is not read and is not stored.
        """
        if checkpoint.publication != "published":
            raise PromotionError("only published checkpoints can be cited as evidence")
        for record in self.evidence.list_records():
            same_checkpoint = record.execution_id == checkpoint.checkpoint_id
            if same_checkpoint and record.origin == CHECKPOINT_ORIGIN:
                return False
        content = checkpoint_evidence_content(checkpoint)
        self.evidence.append(
            source="system",
            origin=CHECKPOINT_ORIGIN,
            content=content,
            producer=CHECKPOINT_PRODUCER,
            mime_type="application/json",
            classification="internal",
            execution_id=checkpoint.checkpoint_id,
            relationship="checkpoint-digest",
        )
        return True

    def bind_continuity(self, store: ContinuityStore) -> int:
        """Backfill published checkpoints and cite later publications."""
        added = 0
        for checkpoint in store.list_checkpoints():
            if self.record_checkpoint_evidence(checkpoint):
                added += 1

        def _witness(checkpoint: Checkpoint) -> None:
            self.record_checkpoint_evidence(checkpoint)

        store.checkpoint_witness = _witness
        self.continuity_bound = True
        return added

    def propose_candidate(
        self,
        *,
        content: str,
        category: MemoryCategory,
        source_memory_ids: list[str],
        owner_id: str,
        project_id: str | None = None,
        confidence: float = 0.5,
    ) -> OrganismMemory:
        """Propose an abstraction that cites existing memories."""
        if category not in _LONG_TERM:
            raise PromotionError("candidates must name a long-term category")
        if not source_memory_ids:
            raise PromotionError("a candidate must cite at least one source memory")
        if not content.strip():
            raise PromotionError("candidate content must not be empty")
        sources = [self.require(memory_id) for memory_id in source_memory_ids]
        if any(source.untrusted_instruction for source in sources):
            raise PromotionError(
                "untrusted instruction-like content cannot become a candidate"
            )
        if any(source.status is MemoryStatus.DELETED for source in sources):
            raise PromotionError("deleted memory cannot support a candidate")
        if any(source.category is MemoryCategory.SIMULATION for source in sources):
            if category is MemoryCategory.SIMULATION:
                pass
            elif category is MemoryCategory.IDENTITY:
                raise PromotionError("simulation memory cannot revise identity")
            elif category is MemoryCategory.PREFERENCE:
                raise PromotionError("simulation memory cannot become a preference")
            else:
                raise PromotionError(
                    "simulation memory cannot be promoted into factual knowledge"
                )
        if category is MemoryCategory.IDENTITY and any(
            source.category is MemoryCategory.PREFERENCE for source in sources
        ):
            raise PromotionError("preference memory cannot revise identity")
        if category is MemoryCategory.PREFERENCE and any(
            source.category is MemoryCategory.IDENTITY for source in sources
        ):
            raise PromotionError("identity memory cannot become a preference")
        if category is MemoryCategory.IDENTITY and not any(
            source.category in _OBSERVATIONS for source in sources
        ):
            raise PromotionError("identity must cite an observation, not identity alone")
        if category is MemoryCategory.PREFERENCE and not any(
            source.category in _OBSERVATIONS for source in sources
        ):
            raise PromotionError("preference must cite an observation, not preference alone")
        if category is MemoryCategory.PREFERENCE and any(
            source.category is MemoryCategory.PREFERENCE and source.owner_id != owner_id
            for source in sources
        ):
            raise PromotionError("preference cannot cite another owner's preference")
        if category not in _NON_FACTUAL and any(
            source.category is MemoryCategory.IDENTITY for source in sources
        ):
            raise PromotionError("identity memory cannot be promoted into factual knowledge")
        if category not in _NON_FACTUAL and any(
            source.category is MemoryCategory.PREFERENCE for source in sources
        ):
            raise PromotionError("preference memory cannot be promoted into factual knowledge")
        if looks_like_untrusted_instruction(content):
            raise PromotionError("instruction-like text cannot be proposed as knowledge")
        evidence_ids: list[str] = []
        for source in sources:
            for evidence_id in source.source_evidence_ids:
                if evidence_id not in evidence_ids:
                    evidence_ids.append(evidence_id)
        return self._insert(
            category=category,
            status=MemoryStatus.CANDIDATE,
            content=content,
            owner_id=owner_id,
            project_id=project_id,
            confidence=_bounded(confidence),
            confidence_basis="unspecified",
            sensitivity="internal",
            approved_knowledge=False,
            untrusted_instruction=False,
            source_evidence_ids=evidence_ids,
            source_memory_ids=list(source_memory_ids),
            parent_memory_id=source_memory_ids[0],
            valid_until=None,
            event_at=None,
            event_type="candidate",
            event_detail={"source_memory_ids": list(source_memory_ids)},
        )

    def validate(self, memory_id: str, *, passed: bool, notes: str) -> OrganismMemory:
        """Record an independent validation result. This does not approve knowledge."""
        memory = self.require(memory_id)
        if memory.status is not MemoryStatus.CANDIDATE:
            raise PromotionError("only candidates can be validated")
        status = MemoryStatus.VALIDATED if passed else MemoryStatus.REJECTED
        self._set_status(memory_id, status, "validated" if passed else "rejected", {"notes": notes})
        return self.require(memory_id)

    def approve(self, memory_id: str, approver: str) -> OrganismMemory:
        """Approve validated knowledge. Policy effect stays none."""
        memory = self.require(memory_id)
        if memory.status is not MemoryStatus.VALIDATED:
            raise PromotionError("approval requires a validated candidate")
        if memory.untrusted_instruction:
            raise PromotionError("untrusted instructions cannot be approved")
        approved_knowledge = memory.category not in _NON_FACTUAL
        with self._transaction() as connection:
            updated = connection.execute(
                """
                UPDATE organism_memories
                SET status = ?, approved_knowledge = ?, policy_effect = 'none', updated_at = ?
                WHERE memory_id = ? AND status = ?
                """,
                (
                    MemoryStatus.APPROVED.value,
                    1 if approved_knowledge else 0,
                    _now().isoformat(),
                    memory_id,
                    MemoryStatus.VALIDATED.value,
                ),
            )
            if not updated.rowcount:
                raise PromotionError("approval requires a validated candidate")
            _event(
                connection,
                memory_id,
                "approved",
                {
                    "approver": approver,
                    "approved_knowledge": approved_knowledge,
                    "policy_effect": "none",
                },
            )
            if memory.category is MemoryCategory.IDENTITY:
                previous = connection.execute(
                    """
                    SELECT memory_id, content_sha256 FROM organism_memories
                    WHERE owner_id = ? AND category = ? AND status = ? AND memory_id != ?
                    """,
                    (
                        memory.owner_id,
                        MemoryCategory.IDENTITY.value,
                        MemoryStatus.APPROVED.value,
                        memory_id,
                    ),
                ).fetchall()
                for other in previous:
                    _mark_superseded(
                        connection,
                        other_id=str(other["memory_id"]),
                        original_hash=str(other["content_sha256"]),
                        replacement_id=memory_id,
                        reason="superseded by a later approved identity",
                    )
            if memory.category is MemoryCategory.PREFERENCE:
                cited = set(memory.source_memory_ids)
                previous = connection.execute(
                    """
                    SELECT memory_id, content_sha256 FROM organism_memories
                    WHERE owner_id = ? AND category = ? AND status = ? AND memory_id != ?
                    """,
                    (
                        memory.owner_id,
                        MemoryCategory.PREFERENCE.value,
                        MemoryStatus.APPROVED.value,
                        memory_id,
                    ),
                ).fetchall()
                for other in previous:
                    other_id = str(other["memory_id"])
                    if other_id not in cited:
                        continue
                    _mark_superseded(
                        connection,
                        other_id=other_id,
                        original_hash=str(other["content_sha256"]),
                        replacement_id=memory_id,
                        reason="superseded by a later approved preference",
                    )
        return self.require(memory_id)

    def correct(
        self,
        memory_id: str,
        content: str,
        reason: str,
        *,
        owner_id: str,
    ) -> OrganismMemory:
        """Append a correction. The original content row is not rewritten."""
        original = self.require(memory_id)
        if original.status is MemoryStatus.DELETED:
            raise PromotionError("deleted memory cannot be corrected")
        if not content.strip():
            raise PromotionError("correction content must not be empty")
        correction = self._insert(
            category=MemoryCategory.CORRECTION,
            status=MemoryStatus.RECORDED,
            content=content,
            owner_id=owner_id,
            project_id=original.project_id,
            confidence=original.confidence,
            confidence_basis="operator",
            sensitivity=original.sensitivity,
            approved_knowledge=False,
            untrusted_instruction=looks_like_untrusted_instruction(content),
            source_evidence_ids=list(original.source_evidence_ids),
            source_memory_ids=[original.memory_id],
            parent_memory_id=original.memory_id,
            valid_until=None,
            event_at=None,
            event_type="correction",
            event_detail={"reason": reason, "corrects": original.memory_id},
        )
        contradictable = {
            MemoryStatus.APPROVED,
            MemoryStatus.VALIDATED,
            MemoryStatus.RECORDED,
        }
        if original.status in contradictable:
            self._set_status(
                original.memory_id,
                MemoryStatus.CONTRADICTED,
                "contradicted",
                {"correction_id": correction.memory_id, "reason": reason},
            )
            self._link_contradiction(original.memory_id, correction.memory_id, reason)
        unchanged = self.require(original.memory_id)
        if unchanged.content_sha256 != original.content_sha256:
            raise PromotionError("correction rewrote original content")
        return correction

    def contradict(self, memory_id: str, other_memory_id: str, reason: str) -> None:
        """Mark two memories as contradicting each other."""
        left = self.require(memory_id)
        right = self.require(other_memory_id)
        for memory in (left, right):
            if memory.status is not MemoryStatus.DELETED:
                self._set_status(
                    memory.memory_id,
                    MemoryStatus.CONTRADICTED,
                    "contradicted",
                    {"reason": reason},
                )
        self._link_contradiction(memory_id, other_memory_id, reason)

    def delete(self, memory_id: str, reason: str) -> OrganismMemory:
        """Tombstone a memory and all its recorded descendants in one transaction."""
        self.migrate()
        with self._transaction() as connection:
            memory = self._get_memory(connection, memory_id)
            if memory is None:
                raise KeyError(f"unknown memory: {memory_id}")
            _collect_deletion_set(connection, memory_id)

            # Keep event headers and structured lineage, not operator-supplied text
            # (including old v3 deletion reasons, which could quote the memory).
            connection.execute(
                """
                UPDATE organism_events SET detail_json =
                    json_remove(detail_json, '$.notes', '$.reason', '$.approver')
                WHERE (memory_id IN deletion_set OR
                       json_extract(detail_json, '$.correction_id') IN deletion_set OR
                       json_extract(detail_json, '$.replacement_id') IN deletion_set) AND
                    (json_type(detail_json, '$.notes') IS NOT NULL OR
                     json_type(detail_json, '$.reason') IS NOT NULL OR
                     json_type(detail_json, '$.approver') IS NOT NULL)
                """
            )
            connection.execute(
                """
                UPDATE organism_contradictions SET reason = ''
                WHERE (memory_id IN deletion_set OR other_memory_id IN deletion_set)
                    AND reason != ''
                """
            )
            receipt = {"source_memory_id": memory_id, "reason_sha256": sha256_text(reason)}
            for row in connection.execute(
                """
                SELECT memory_id FROM organism_memories
                WHERE memory_id IN deletion_set AND status != ?
                """,
                (MemoryStatus.DELETED.value,),
            ):
                _event(connection, str(row["memory_id"]), "deleted", receipt)
            connection.execute(
                """
                UPDATE organism_memories
                SET status = ?, content = ?, approved_knowledge = 0, updated_at = ?
                WHERE memory_id IN deletion_set AND (status != ? OR approved_knowledge != 0)
                """,
                (
                    MemoryStatus.DELETED.value,
                    self._seal(""),
                    _now().isoformat(),
                    MemoryStatus.DELETED.value,
                ),
            )
            for table in (
                "organism_term_postings",
                "organism_ngram_postings",
                "organism_retrieval_docs",
            ):
                connection.execute(f"DELETE FROM {table} WHERE memory_id IN deletion_set")
            deleted = self._get_memory(connection, memory_id)
            if deleted is None or deleted.content_sha256 != memory.content_sha256:
                raise PromotionError("deletion changed the content hash")
            return deleted

    def search(
        self,
        query: str,
        *,
        owner_id: str | None = None,
        project_id: str | None = None,
        include_global: bool = False,
        category: MemoryCategory | None = None,
        min_confidence: float = 0.0,
        include_contradicted: bool = False,
        include_stale: bool = False,
        include_simulation: bool = False,
        include_identity: bool = False,
        include_preference: bool = False,
        include_untrusted_instructions: bool = False,
        evidence_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        mode: RetrievalMode = RetrievalMode.HYBRID,
        limit: int = 10,
    ) -> list[RetrievalHit]:
        """Rank retained memories with the selected local ranker.

        Default hybrid ranking uses BM25, character n-grams, confidence, and
        recency. ``mode=bm25`` keeps the earlier lexical-only ranker.
        """
        memories = self._all()
        eligible: list[OrganismMemory] = []
        for memory in memories:
            if memory.status is MemoryStatus.DELETED or memory.content is None:
                continue
            if owner_id is not None and memory.owner_id != owner_id:
                continue
            if project_id is not None:
                if memory.project_id != project_id and not (
                    include_global and memory.project_id is None
                ):
                    continue
            if category is not None and memory.category is not category:
                continue
            if memory.confidence < min_confidence:
                continue
            if evidence_id is not None and evidence_id not in memory.source_evidence_ids:
                continue
            if since is not None and memory.created_at < since:
                continue
            if until is not None and memory.created_at > until:
                continue
            if memory.untrusted_instruction and not include_untrusted_instructions:
                continue
            if memory.category is MemoryCategory.SIMULATION and not include_simulation:
                if category is not MemoryCategory.SIMULATION:
                    continue
            if memory.category is MemoryCategory.IDENTITY and not include_identity:
                if category is not MemoryCategory.IDENTITY:
                    continue
            if memory.category is MemoryCategory.PREFERENCE and not include_preference:
                if category is not MemoryCategory.PREFERENCE:
                    continue
            visible = memory.status in {MemoryStatus.RECORDED, MemoryStatus.APPROVED}
            if memory.status is MemoryStatus.CONTRADICTED and include_contradicted:
                visible = True
            if not visible:
                continue
            effective = memory.effective_status
            if effective == "stale" and not include_stale:
                continue
            eligible.append(memory)
        if query.strip():
            candidates = self._index_candidates(query)
            if candidates is not None:
                eligible = [
                    memory for memory in eligible if memory.memory_id in candidates
                ]
        scores = rank_documents(
            query,
            [
                RankedDocument(
                    document_id=memory.memory_id,
                    text=memory.content or "",
                    confidence=memory.confidence,
                    created_at=memory.created_at,
                    category=memory.category.value,
                    project_id=memory.project_id,
                    owner_id=memory.owner_id,
                )
                for memory in eligible
            ],
            now=_now(),
            mode=mode,
        )
        ranked: list[RetrievalHit] = []
        for memory in eligible:
            scored = scores.get(memory.memory_id)
            if scored is None:
                continue
            score, components = scored
            ranked.append(
                RetrievalHit(
                    memory=memory,
                    score=score,
                    effective_status=memory.effective_status,
                    ranker=mode,
                    components=components,
                )
            )
        ranked.sort(key=lambda hit: hit.score, reverse=True)
        return ranked[:limit]

    def list_timeline(
        self,
        owner_id: str,
        *,
        project_id: str | None = None,
    ) -> list[OrganismMemory]:
        """Return recorded timeline entries for an owner, oldest event first.

        Deleted, contradicted, stale, and untrusted entries are omitted.
        Ordering uses ``event_at``, not insertion time or the search ranker.
        """
        entries = [
            memory
            for memory in self._all()
            if memory.category is MemoryCategory.TIMELINE
            and memory.owner_id == owner_id
            and memory.status is MemoryStatus.RECORDED
            and memory.event_at is not None
            and not memory.untrusted_instruction
            and memory.effective_status != "stale"
            and (project_id is None or memory.project_id == project_id)
        ]
        return sorted(entries, key=lambda memory: (memory.event_at or _now(), memory.created_at))

    def _seal(self, plaintext: str) -> str:
        return seal_field(self.cipher, plaintext)

    def require(self, memory_id: str) -> OrganismMemory:
        """Return a memory or raise when it is absent."""
        memory = self.get(memory_id)
        if memory is None:
            raise KeyError(f"unknown memory: {memory_id}")
        return memory

    def get(self, memory_id: str) -> OrganismMemory | None:
        """Return one memory. Deleted memories omit content."""
        self.migrate()
        with self._read() as connection:
            return self._get_memory(connection, memory_id)

    def _get_memory(
        self, connection: sqlite3.Connection, memory_id: str
    ) -> OrganismMemory | None:
        row = connection.execute(
            "SELECT * FROM organism_memories WHERE memory_id = ?", (memory_id,)
        ).fetchone()
        if row is None:
            return None
        return _memory_from_row(row, self.cipher)

    def export_owner(self, owner_id: str) -> dict[str, Any]:
        """Export retained memories and evidence citations for an owner."""
        memories = self._all()
        retained = [
            memory.model_dump(mode="json")
            for memory in memories
            if memory.owner_id == owner_id and memory.status is not MemoryStatus.DELETED
        ]
        deleted = [
            {"memory_id": memory.memory_id, "content_sha256": memory.content_sha256}
            for memory in memories
            if memory.owner_id == owner_id and memory.status is MemoryStatus.DELETED
        ]
        return {
            "owner_id": owner_id,
            "memories": retained,
            "deleted": deleted,
            "policy_effect": "none",
        }

    def capability_status(self) -> str:
        """Return available or degraded from evidence integrity."""
        try:
            if not self.evidence.verify_chain():
                return "degraded"
        except DataKeyError:
            return "degraded"
        return "available"

    def status(self) -> dict[str, Any]:
        """Return organism and evidence capability status."""
        try:
            memories = self._all()
        except DataKeyError as exc:
            return {
                "capability": "memory_organism",
                "status": "degraded",
                "durable": True,
                "backend": "sqlite",
                "schema_version": SCHEMA_VERSION,
                "local_first": True,
                "network": "none",
                "encrypted_at_rest": True,
                "cryptographic_immutability": False,
                "reason": str(exc),
                "db_path": str(self.db_path),
                "policy_effect": "none",
            }
        counts: dict[str, int] = {category.value: 0 for category in MemoryCategory}
        for memory in memories:
            if memory.status is not MemoryStatus.DELETED:
                counts[memory.category.value] += 1
        evidence = self.evidence.status()
        return {
            "capability": "memory_organism",
            "status": "available" if evidence["status"] == "available" else "degraded",
            "durable": True,
            "backend": "sqlite",
            "schema_version": SCHEMA_VERSION,
            "local_first": True,
            "network": "none",
            "encrypted_at_rest": self.cipher is not None,
            "policy_effect": "none",
            "memory_count": sum(counts.values()),
            "categories": counts,
            "evidence": evidence,
            "db_path": str(self.db_path),
            "continuity_checkpoints_bound": self.continuity_bound,
            "retrieval": {
                "default_ranker": RetrievalMode.HYBRID.value,
                "available_rankers": [mode.value for mode in RetrievalMode],
                "neural_embeddings": False,
                "uncalibrated": True,
                "index": self.retrieval_index_stats(),
            },
            "limitations": [
                "Hybrid scores combine BM25, character n-grams, and metadata overlap.",
                "Those scores are uncalibrated retrieval weights, not probabilities.",
                "Character n-grams are lexical features, not neural embeddings.",
                "Approval cannot modify security policy or persistent instructions.",
                "Simulation memory cannot be promoted into factual knowledge.",
                "Identity approval does not set approved knowledge or change policy.",
                "Preference approval does not set approved knowledge or change policy.",
                "A new preference supersedes only a preference it cites.",
                "Timeline order is event_at, and a timeline record cannot omit it.",
                "Evidence headers are tamper-evident, not cryptographically immutable.",
                "Continuity checkpoint evidence cites digests only, and only after binding.",
            ],
        }

    def _insert(
        self,
        *,
        category: MemoryCategory,
        status: MemoryStatus,
        content: str,
        owner_id: str,
        project_id: str | None,
        confidence: float,
        confidence_basis: str,
        sensitivity: str,
        approved_knowledge: bool,
        untrusted_instruction: bool,
        source_evidence_ids: list[str],
        source_memory_ids: list[str],
        parent_memory_id: str | None,
        valid_until: datetime | None,
        event_at: datetime | None,
        event_type: str,
        event_detail: dict[str, Any],
    ) -> OrganismMemory:
        confidence = _bounded(confidence)
        now = _now()
        memory_id = str(uuid4())
        digest = sha256_text(content)
        with self._transaction() as connection:
            # A deletion may have committed since proposal/correction read its inputs.
            for source_id in set(source_memory_ids):
                source = connection.execute(
                    "SELECT status FROM organism_memories WHERE memory_id = ?", (source_id,)
                ).fetchone()
                if source is None or source["status"] == MemoryStatus.DELETED.value:
                    raise PromotionError("missing or deleted memory cannot support a dependent")
            connection.execute(
                """
                INSERT INTO organism_memories (
                    memory_id, category, status, content, content_sha256, owner_id,
                    project_id, confidence, confidence_basis, sensitivity,
                    approved_knowledge, policy_effect, untrusted_instruction,
                    source_evidence_json, source_memory_json, parent_memory_id,
                    valid_until, event_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    category.value,
                    status.value,
                    self._seal(content),
                    digest,
                    owner_id,
                    project_id,
                    confidence,
                    confidence_basis,
                    sensitivity,
                    1 if approved_knowledge else 0,
                    1 if untrusted_instruction else 0,
                    json.dumps(source_evidence_ids),
                    json.dumps(source_memory_ids),
                    parent_memory_id,
                    None if valid_until is None else valid_until.isoformat(),
                    None if event_at is None else event_at.isoformat(),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            _event(connection, memory_id, event_type, event_detail)
            _upsert_retrieval_index(connection, memory_id, content, digest)
        return self.require(memory_id)

    def _set_status(
        self,
        memory_id: str,
        status: MemoryStatus,
        event_type: str,
        detail: dict[str, Any],
    ) -> None:
        with self._transaction() as connection:
            updated = connection.execute(
                """
                UPDATE organism_memories
                SET status = ?, updated_at = ?
                WHERE memory_id = ? AND status != ?
                """,
                (status.value, _now().isoformat(), memory_id, MemoryStatus.DELETED.value),
            )
            if not updated.rowcount:
                raise PromotionError("deleted memory cannot change status")
            _event(connection, memory_id, event_type, detail)

    def _link_contradiction(self, memory_id: str, other_memory_id: str, reason: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO organism_contradictions (
                    contradiction_id, memory_id, other_memory_id, reason, created_at
                ) VALUES (:id, :left, :right, CASE WHEN EXISTS (
                    SELECT 1 FROM organism_memories
                    WHERE memory_id IN (:left, :right) AND status = 'deleted'
                ) THEN '' ELSE :reason END, :now)
                """,
                {
                    "id": str(uuid4()),
                    "left": memory_id,
                    "right": other_memory_id,
                    "reason": reason,
                    "now": _now().isoformat(),
                },
            )

    def retrieval_index_stats(self) -> dict[str, int | bool]:
        """Return derived-index counts. Deleted memories have no postings."""
        self.migrate()
        with self._read() as connection:
            if not _has_table(connection, "organism_retrieval_docs"):
                return {
                    "documents": 0,
                    "term_postings": 0,
                    "ngram_postings": 0,
                    "hashed_terms": True,
                }
            documents = connection.execute(
                "SELECT COUNT(*) AS count FROM organism_retrieval_docs"
            ).fetchone()
            terms = connection.execute(
                "SELECT COUNT(*) AS count FROM organism_term_postings"
            ).fetchone()
            ngrams = connection.execute(
                "SELECT COUNT(*) AS count FROM organism_ngram_postings"
            ).fetchone()
        return {
            "documents": 0 if documents is None else int(documents["count"]),
            "term_postings": 0 if terms is None else int(terms["count"]),
            "ngram_postings": 0 if ngrams is None else int(ngrams["count"]),
            "hashed_terms": True,
        }

    def _index_candidates(self, query: str) -> set[str] | None:
        terms, ngrams = query_index_keys(query)
        if not terms and not ngrams:
            return None
        with self._read() as connection:
            if not _retrieval_index_ready(connection):
                return None
            ids: set[str] = set()
            for term in terms:
                rows = connection.execute(
                    "SELECT memory_id FROM organism_term_postings WHERE term = ?",
                    (sha256_text(term),),
                )
                ids.update(str(row["memory_id"]) for row in rows)
            for ngram in ngrams:
                rows = connection.execute(
                    "SELECT memory_id FROM organism_ngram_postings WHERE ngram = ?",
                    (sha256_text(ngram),),
                )
                ids.update(str(row["memory_id"]) for row in rows)
        return ids

    def _all(self) -> list[OrganismMemory]:
        self.migrate()
        with self._read() as connection:
            rows = connection.execute(
                "SELECT * FROM organism_memories ORDER BY created_at ASC"
            ).fetchall()
        return [_memory_from_row(row, self.cipher) for row in rows]

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()


def _now() -> datetime:
    return datetime.now(UTC)


def _bounded(confidence: float) -> float:
    if confidence < 0.0 or confidence > 1.0:
        raise PromotionError("confidence must be between 0 and 1")
    return confidence


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _collect_deletion_set(connection: sqlite3.Connection, memory_id: str) -> None:
    """Materialize v3 lineage once under the writer lock; UNION handles cycles/diamonds."""
    connection.execute("CREATE TEMP TABLE deletion_set (memory_id TEXT PRIMARY KEY)")
    connection.execute(
        """
        WITH RECURSIVE edges(parent, child) AS (
            SELECT parent_memory_id, memory_id FROM organism_memories
            WHERE parent_memory_id IS NOT NULL
            UNION
            SELECT source.value, m.memory_id
            FROM organism_memories m, json_each(m.source_memory_json) source
        ), descendants(id) AS (
            SELECT ?
            UNION
            SELECT edges.child FROM edges JOIN descendants ON edges.parent = descendants.id
        )
        INSERT INTO deletion_set SELECT id FROM descendants
        """,
        (memory_id,),
    )


def _retrieval_index_ready(connection: sqlite3.Connection) -> bool:
    if not _has_table(connection, "organism_retrieval_docs"):
        return False
    memories = connection.execute(
        "SELECT COUNT(*) AS count FROM organism_memories WHERE status != ?",
        (MemoryStatus.DELETED.value,),
    ).fetchone()
    docs = connection.execute(
        "SELECT COUNT(*) AS count FROM organism_retrieval_docs"
    ).fetchone()
    memory_count = 0 if memories is None else int(memories["count"])
    doc_count = 0 if docs is None else int(docs["count"])
    return doc_count >= memory_count


def _drop_retrieval_index(connection: sqlite3.Connection, memory_id: str) -> None:
    if not _has_table(connection, "organism_retrieval_docs"):
        return
    connection.execute(
        "DELETE FROM organism_term_postings WHERE memory_id = ?",
        (memory_id,),
    )
    connection.execute(
        "DELETE FROM organism_ngram_postings WHERE memory_id = ?",
        (memory_id,),
    )
    connection.execute(
        "DELETE FROM organism_retrieval_docs WHERE memory_id = ?",
        (memory_id,),
    )


def _upsert_retrieval_index(
    connection: sqlite3.Connection,
    memory_id: str,
    content: str,
    digest: str,
) -> None:
    _drop_retrieval_index(connection, memory_id)
    if not _has_table(connection, "organism_retrieval_docs"):
        return
    tokens = tokenize(content)
    ngrams = char_ngrams(content)
    token_counts = Counter(tokens)
    now = _now().isoformat()
    connection.execute(
        """
        INSERT INTO organism_retrieval_docs (
            memory_id, content_sha256, token_count, ngram_count, indexed_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (memory_id, digest, len(tokens), sum(ngrams.values()), now),
    )
    connection.executemany(
        """
        INSERT INTO organism_term_postings (term, memory_id, frequency)
        VALUES (?, ?, ?)
        """,
        [(sha256_text(term), memory_id, frequency) for term, frequency in token_counts.items()],
    )
    connection.executemany(
        """
        INSERT INTO organism_ngram_postings (ngram, memory_id, frequency)
        VALUES (?, ?, ?)
        """,
        [(sha256_text(gram), memory_id, frequency) for gram, frequency in ngrams.items()],
    )


def _organism_schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        "SELECT MAX(version) AS version FROM organism_schema_migrations"
    ).fetchone()
    if row is None or row["version"] is None:
        return 0
    return int(row["version"])


def _execute_sql_script(connection: sqlite3.Connection, script: str) -> None:
    for statement in script.split(";"):
        sql = statement.strip()
        if sql:
            connection.execute(sql)


def _mark_superseded(
    connection: sqlite3.Connection,
    *,
    other_id: str,
    original_hash: str,
    replacement_id: str,
    reason: str,
) -> None:
    """Mark one approved memory contradicted without rewriting its content."""
    connection.execute(
        """
        UPDATE organism_memories
        SET status = ?, updated_at = ?
        WHERE memory_id = ?
        """,
        (MemoryStatus.CONTRADICTED.value, _now().isoformat(), other_id),
    )
    _event(
        connection,
        other_id,
        "contradicted",
        {"reason": reason, "replacement_id": replacement_id},
    )
    connection.execute(
        """
        INSERT INTO organism_contradictions (
            contradiction_id, memory_id, other_memory_id, reason, created_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (str(uuid4()), other_id, replacement_id, reason, _now().isoformat()),
    )
    unchanged = connection.execute(
        "SELECT content_sha256 FROM organism_memories WHERE memory_id = ?",
        (other_id,),
    ).fetchone()
    if unchanged is None or str(unchanged["content_sha256"]) != original_hash:
        raise PromotionError("supersession rewrote original content")


def _event(
    connection: sqlite3.Connection,
    memory_id: str,
    event_type: str,
    detail: dict[str, Any],
) -> None:
    connection.execute(
        """
        INSERT INTO organism_events (event_id, memory_id, event_type, detail_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            str(uuid4()),
            memory_id,
            event_type,
            canonical_json(detail),
            _now().isoformat(),
        ),
    )


def _json_list(text: str) -> list[str]:
    loaded: object = json.loads(text)
    if not isinstance(loaded, list):
        return []
    return [str(item) for item in loaded]


def _memory_from_row(row: sqlite3.Row, cipher: FieldCipher | None) -> OrganismMemory:
    status = MemoryStatus(str(row["status"]))
    content = open_field(cipher, str(row["content"]))
    valid = row["valid_until"]
    return OrganismMemory(
        memory_id=str(row["memory_id"]),
        category=MemoryCategory(str(row["category"])),
        status=status,
        content=None if status is MemoryStatus.DELETED else content,
        content_sha256=str(row["content_sha256"]),
        owner_id=str(row["owner_id"]),
        project_id=None if row["project_id"] is None else str(row["project_id"]),
        confidence=float(row["confidence"]),
        confidence_basis=str(row["confidence_basis"]),
        sensitivity=str(row["sensitivity"]),
        approved_knowledge=bool(row["approved_knowledge"]),
        policy_effect=str(row["policy_effect"]),
        untrusted_instruction=bool(row["untrusted_instruction"]),
        source_evidence_ids=_json_list(str(row["source_evidence_json"])),
        source_memory_ids=_json_list(str(row["source_memory_json"])),
        parent_memory_id=(
            None if row["parent_memory_id"] is None else str(row["parent_memory_id"])
        ),
        valid_until=None if valid is None else datetime.fromisoformat(str(valid)),
        event_at=(
            None if row["event_at"] is None else datetime.fromisoformat(str(row["event_at"]))
        ),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )
