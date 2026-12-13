"""Durable local store for symbolic facts, consent, and deletion requests.

The graph is SQLite. Confidence values and cosine scores stay uncalibrated.
No weights are downloaded.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from gaia.memory.symbolic import EvidenceConflict, FactEvidence, FactProvenance, SymbolicFact


@dataclass(frozen=True, slots=True)
class StoredDeletion:
    """One deletion request row loaded from SQLite."""

    request_id: str
    owner_id: str
    scope: str
    reason: str
    status: str
    requested_at: datetime
    reviewed_at: datetime | None


class SQLiteFactGraph:
    """Symbolic facts, consent, and deletion requests in one SQLite file."""

    def __init__(self, db_path: Path | str = Path(".gaia/facts.sqlite3")) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def load_facts(self, owner_id: str | None = None) -> list[SymbolicFact]:
        """Without a filter, preserve the legacy inventory including unowned facts."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM symbolic_facts"
                + (" WHERE owner_id = ?" if owner_id is not None else "")
                + " ORDER BY rowid",
                () if owner_id is None else (owner_id,),
            ).fetchall()
        return [_fact_from_row(row) for row in rows]

    def fact_count(self) -> int:
        with self._connect() as connection:
            return int(connection.execute("SELECT count(*) FROM symbolic_facts").fetchone()[0])

    def save_fact(self, fact: SymbolicFact) -> None:
        """Upsert an uncited fact; a receipt pins the claims at both ends."""
        with self._write_for(fact.owner_id) as connection:
            row = connection.execute(
                "SELECT * FROM symbolic_facts WHERE fact_id = ?", (fact.fact_id,)
            ).fetchone()
            if row is not None:
                if row["owner_id"] != fact.owner_id:
                    raise EvidenceConflict("cannot reassign a symbolic fact")
                if _fact_from_row(row) == fact:
                    return
                if connection.execute(
                    "SELECT 1 FROM fact_evidence WHERE fact_id = ? OR contradicts_fact_id = ?",
                    (fact.fact_id, fact.fact_id),
                ).fetchone():
                    raise EvidenceConflict("cannot replace a fact referenced by a citation")
            connection.execute(
                """
                INSERT INTO symbolic_facts (
                    fact_id, subject, predicate, object, confidence,
                    metadata_json, created_at, owner_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(fact_id) DO UPDATE SET
                    subject = excluded.subject,
                    predicate = excluded.predicate,
                    object = excluded.object,
                    confidence = excluded.confidence,
                    metadata_json = excluded.metadata_json,
                    created_at = excluded.created_at,
                    owner_id = excluded.owner_id
                """,
                (
                    fact.fact_id,
                    fact.subject,
                    fact.predicate,
                    fact.object,
                    fact.confidence,
                    json.dumps(fact.metadata, sort_keys=True),
                    fact.created_at.isoformat(),
                    fact.owner_id,
                ),
            )

    @contextmanager
    def _write_for(self, owner_id: str | None) -> Iterator[sqlite3.Connection]:
        with self._connect() as connection:
            # Serialize the authoritative consent check, ownership checks and write
            # with revocations and other writers (including other serving processes).
            connection.execute("BEGIN IMMEDIATE")
            state = connection.execute(
                "SELECT state FROM memory_consent WHERE owner_id = ?", (owner_id,)
            ).fetchone()
            if state is not None and state["state"] == "revoked":
                raise PermissionError(f"memory consent revoked for owner: {owner_id}")
            yield connection

    def cite(self, item: FactEvidence) -> FactEvidence:
        with self._write_for(item.owner_id) as connection:
            _require_owned_fact(connection, item.owner_id, item.fact_id)
            if item.contradicts_fact_id is not None:
                _require_owned_fact(connection, item.owner_id, item.contradicts_fact_id)
            previous = connection.execute(
                "SELECT * FROM fact_evidence WHERE fact_id = ? AND evidence_id = ?",
                (item.fact_id, item.evidence_id),
            ).fetchone()
            if previous is not None:
                return _evidence_from_row(previous).replay(item)
            connection.execute(
                """
                INSERT INTO fact_evidence
                  (owner_id, fact_id, evidence_id, source_ref, excerpt, contradicts_fact_id,
                   recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.owner_id,
                    item.fact_id,
                    item.evidence_id,
                    item.source_ref,
                    item.excerpt,
                    item.contradicts_fact_id,
                    item.recorded_at.isoformat(),
                ),
            )
        return item

    def provenance(self, owner_id: str, fact_id: str) -> FactProvenance:
        with self._connect() as connection:
            connection.execute("BEGIN")
            _require_owned_fact(connection, owner_id, fact_id)
            rows = connection.execute(
                """
                SELECT * FROM fact_evidence
                WHERE owner_id = ? AND (fact_id = ? OR contradicts_fact_id = ?) ORDER BY rowid
                """,
                (owner_id, fact_id, fact_id),
            ).fetchall()
        return FactProvenance.from_receipts(
            owner_id, fact_id, [_evidence_from_row(r) for r in rows]
        )

    def load_consent(self) -> dict[str, str]:
        """Return owner id to consent state."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT owner_id, state FROM memory_consent"
            ).fetchall()
        return {str(row["owner_id"]): str(row["state"]) for row in rows}

    def owner_consent(self, owner_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state FROM memory_consent WHERE owner_id = ?", (owner_id,)
            ).fetchone()
        return None if row is None else str(row["state"])

    def save_consent(self, owner_id: str, state: str) -> None:
        """Insert or replace one owner's consent state."""
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO memory_consent (owner_id, state)
                VALUES (?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET state = excluded.state
                """,
                (owner_id, state),
            )

    def load_deletions(self) -> list[StoredDeletion]:
        """Return every deletion request, pending and reviewed."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT request_id, owner_id, scope, reason, status,
                       requested_at, reviewed_at
                FROM deletion_requests
                """
            ).fetchall()
        return [_deletion_from_row(row) for row in rows]

    def save_deletion(self, deletion: StoredDeletion) -> None:
        """Insert or replace one deletion request."""
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO deletion_requests (
                    request_id, owner_id, scope, reason, status,
                    requested_at, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    owner_id = excluded.owner_id,
                    scope = excluded.scope,
                    reason = excluded.reason,
                    status = excluded.status,
                    requested_at = excluded.requested_at,
                    reviewed_at = excluded.reviewed_at
                """,
                (
                    deletion.request_id,
                    deletion.owner_id,
                    deletion.scope,
                    deletion.reason,
                    deletion.status,
                    deletion.requested_at.isoformat(),
                    None if deletion.reviewed_at is None else deletion.reviewed_at.isoformat(),
                ),
            )

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS symbolic_facts (
                    fact_id TEXT PRIMARY KEY,
                    subject TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    object TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    owner_id TEXT
                )
                """
            )
            # CREATE TABLE IF NOT EXISTS does not add columns to an existing file.
            _ensure_fact_owner_column(connection)
            # Composite FKs make it impossible to link claims from different owners.
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS symbolic_facts_owned "
                "ON symbolic_facts (owner_id, fact_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS fact_evidence (
                    owner_id TEXT NOT NULL,
                    fact_id TEXT NOT NULL,
                    evidence_id TEXT NOT NULL,
                    source_ref TEXT NOT NULL,
                    excerpt TEXT NOT NULL,
                    contradicts_fact_id TEXT CHECK (contradicts_fact_id != fact_id),
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (fact_id, evidence_id),
                    FOREIGN KEY (owner_id, fact_id) REFERENCES symbolic_facts (owner_id, fact_id),
                    FOREIGN KEY (owner_id, contradicts_fact_id)
                        REFERENCES symbolic_facts (owner_id, fact_id)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS fact_evidence_challenged ON "
                "fact_evidence (contradicts_fact_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_consent (
                    owner_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS deletion_requests (
                    request_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    requested_at TEXT NOT NULL,
                    reviewed_at TEXT
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.row_factory = sqlite3.Row
        return connection


def _require_owned_fact(connection: sqlite3.Connection, owner_id: str, fact_id: str) -> None:
    if not connection.execute(
        "SELECT 1 FROM symbolic_facts WHERE owner_id = ? AND fact_id = ?", (owner_id, fact_id)
    ).fetchone():
        raise KeyError("fact not found")


def _evidence_from_row(row: sqlite3.Row) -> FactEvidence:
    return FactEvidence(
        owner_id=row["owner_id"],
        fact_id=row["fact_id"],
        evidence_id=row["evidence_id"],
        source_ref=row["source_ref"],
        excerpt=row["excerpt"],
        contradicts_fact_id=row["contradicts_fact_id"],
        recorded_at=datetime.fromisoformat(row["recorded_at"]),
    )


def _ensure_fact_owner_column(connection: sqlite3.Connection) -> None:
    columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(symbolic_facts)").fetchall()
    }
    if "owner_id" not in columns:
        connection.execute("ALTER TABLE symbolic_facts ADD COLUMN owner_id TEXT")


def _fact_from_row(row: sqlite3.Row) -> SymbolicFact:
    owner = row["owner_id"]
    return SymbolicFact(
        subject=str(row["subject"]),
        predicate=str(row["predicate"]),
        object=str(row["object"]),
        confidence=float(row["confidence"]),
        metadata=_object_from_json(str(row["metadata_json"])),
        fact_id=str(row["fact_id"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        owner_id=None if owner is None else str(owner),
    )


def _deletion_from_row(row: sqlite3.Row) -> StoredDeletion:
    reviewed = row["reviewed_at"]
    return StoredDeletion(
        request_id=str(row["request_id"]),
        owner_id=str(row["owner_id"]),
        scope=str(row["scope"]),
        reason=str(row["reason"]),
        status=str(row["status"]),
        requested_at=datetime.fromisoformat(str(row["requested_at"])),
        reviewed_at=None if reviewed is None else datetime.fromisoformat(str(reviewed)),
    )


def _object_from_json(raw: str) -> dict[str, Any]:
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        return {}
    return {str(key): value for key, value in loaded.items()}
