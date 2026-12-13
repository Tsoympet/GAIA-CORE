"""Lineage deletion against disposable v3 organism stores."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from gaia.organism.organism import (
    MemoryCategory,
    MemoryOrganism,
    MemoryStatus,
    OrganismMemory,
    PromotionError,
)
from gaia.organism.retrieval import RetrievalMode
from gaia.security.field_cipher import FieldCipher, open_field


def _record(store: MemoryOrganism, text: str) -> OrganismMemory:
    record = store.evidence.append(source="user", origin="fixture", content=text, producer="test")
    return store.record_episodic(record.evidence_id, owner_id="fixture")


def _candidate(store: MemoryOrganism, text: str, *sources: OrganismMemory) -> OrganismMemory:
    return store.propose_candidate(
        content=text,
        category=MemoryCategory.SEMANTIC,
        source_memory_ids=[source.memory_id for source in sources],
        owner_id="fixture",
    )


def _approve(store: MemoryOrganism, memory: OrganismMemory) -> OrganismMemory:
    store.validate(memory.memory_id, passed=True, notes=f"checked {memory.content}")
    return store.approve(memory.memory_id, "fixture")


def _dump(path: Path) -> list[str]:
    with sqlite3.connect(path) as db:
        return list(db.iterdump())


@pytest.mark.parametrize("encrypted", [False, True])
def test_delete_nonfirst_source_erases_approved_descendants(
    tmp_path: Path, encrypted: bool
) -> None:
    path = tmp_path / "synthetic.db"
    cipher = FieldCipher(AESGCM.generate_key(bit_length=256)) if encrypted else None
    store = MemoryOrganism(path, cipher=cipher)
    keep = _record(store, "basalt fixture")
    source = _record(store, "zirconium observation")
    summary = _approve(store, _candidate(store, "zirconium summary", keep, source))
    child = _approve(store, _candidate(store, "zirconium conclusion", summary))
    sibling = _approve(store, _candidate(store, "basalt sibling", keep))
    # Even an independent record citing the same *evidence* is not a descendant.
    independent = store.record_episodic(source.source_evidence_ids[0], owner_id="other")
    expected = {m.memory_id: m.content_sha256 for m in (source, summary, child)}
    for mode in RetrievalMode:
        assert {h.memory.memory_id for h in store.search("zirconium", mode=mode)} == {
            *expected,
            independent.memory_id,
        }

    deleted = store.delete(source.memory_id, "quoted: zirconium observation")
    assert deleted.memory_id == source.memory_id
    store = MemoryOrganism(path, cipher=cipher)
    with sqlite3.connect(path) as db:
        for memory_id, digest in expected.items():
            tombstone = store.require(memory_id)
            assert tombstone.content is None and tombstone.status is MemoryStatus.DELETED
            assert tombstone.content_sha256 == digest and not tombstone.approved_knowledge
            (stored,) = db.execute(
                "SELECT content FROM organism_memories WHERE memory_id = ?", (memory_id,)
            ).fetchone()
            assert open_field(cipher, stored) == ""
            details = db.execute(
                "SELECT event_type, detail_json FROM organism_events WHERE memory_id = ?",
                (memory_id,),
            ).fetchall()
            assert sum(kind == "deleted" for kind, _ in details) == 1
            assert all("zirconium" not in detail for _, detail in details)
        for table in (
            "organism_retrieval_docs",
            "organism_term_postings",
            "organism_ngram_postings",
        ):
            assert {r[0] for r in db.execute(f"SELECT DISTINCT memory_id FROM {table}")} == {
                keep.memory_id,
                sibling.memory_id,
                independent.memory_id,
            }

    for mode in RetrievalMode:
        assert store.search("zirconium", owner_id="fixture", mode=mode) == []
        assert {h.memory.memory_id for h in store.search("", mode=mode)} == {
            keep.memory_id,
            sibling.memory_id,
            independent.memory_id,
        }
    export = store.export_owner("fixture")
    assert {m["memory_id"] for m in export["memories"]} == {keep.memory_id, sibling.memory_id}
    assert export["deleted"] == [
        {"memory_id": memory_id, "content_sha256": digest} for memory_id, digest in expected.items()
    ]
    assert store.require(keep.memory_id) == keep
    assert store.require(sibling.memory_id) == sibling
    assert store.require(independent.memory_id) == independent
    assert store.evidence.verify_chain()
    evidence = store.evidence.get(source.source_evidence_ids[0])
    assert evidence is not None and evidence.content_text == source.content
    after = _dump(path)
    assert store.delete(source.memory_id, "different retry reason") == deleted
    assert _dump(path) == after


def test_retry_old_v3_deletion_follows_both_edge_formats_and_cycles(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    store = MemoryOrganism(path)
    keep = _record(store, "unrelated")
    root = _approve(store, _candidate(store, "old root", keep))
    draft = _candidate(store, "old draft", root)
    leaf = _candidate(store, "old leaf", keep, draft, draft)
    store.validate(leaf.memory_id, passed=True, notes="quotes old leaf")
    correction = store.correct(
        leaf.memory_id, "old correction", "quotes old leaf", owner_id="other"
    )
    # Recreate the state left by old delete: an already tombstoned approved
    # root, a rejected but readable draft, and residual v3 lineage/postings.
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT max(version) FROM organism_schema_migrations").fetchone() == (3,)
        db.execute(
            "UPDATE organism_memories SET status='deleted', content='' WHERE memory_id=?",
            (root.memory_id,),
        )
        db.execute(
            "INSERT INTO organism_events VALUES ('legacy-deletion', ?, 'deleted', ?, 'legacy')",
            (root.memory_id, '{"reason":"old root"}'),
        )
        db.execute(
            "UPDATE organism_memories SET status='rejected', source_memory_json='[]' "
            "WHERE memory_id=?",
            (draft.memory_id,),
        )
        # A legacy parent-only edge into the cycle. Never walk backwards to keep.
        db.execute(
            "UPDATE organism_memories SET parent_memory_id=? WHERE memory_id=?",
            (leaf.memory_id, root.memory_id),
        )
    store = MemoryOrganism(path)
    store.delete(root.memory_id, "retry")
    assert store.require(keep.memory_id) == keep
    for memory in (root, draft, leaf, correction):
        tombstone = store.require(memory.memory_id)
        assert tombstone.status is MemoryStatus.DELETED and tombstone.content is None
        assert (
            not tombstone.approved_knowledge and tombstone.content_sha256 == memory.content_sha256
        )
    assert not store.export_owner("other")["memories"]
    assert store.retrieval_index_stats()["documents"] == 1
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT memory_id, other_memory_id, reason FROM organism_contradictions"
        ).fetchall() == [(leaf.memory_id, correction.memory_id, "")]
        assert db.execute(
            "SELECT event_id, detail_json FROM organism_events "
            "WHERE memory_id=? AND event_type='deleted'",
            (root.memory_id,),
        ).fetchall() == [("legacy-deletion", "{}")]


def test_failed_cascade_rolls_back_content_indexes_and_receipts(tmp_path: Path) -> None:
    path = tmp_path / "failure.db"
    store = MemoryOrganism(path)
    first, source = _record(store, "control"), _record(store, "observation")
    summary = _approve(store, _candidate(store, "summary", first, source))
    child = _approve(store, _candidate(store, "conclusion", summary))
    with sqlite3.connect(path) as db:
        db.execute(
            """CREATE TRIGGER synthetic_failure BEFORE DELETE ON organism_retrieval_docs
            BEGIN SELECT RAISE(ABORT, 'synthetic index failure'); END"""
        )
    before = _dump(path)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic index failure"):
        store.delete(source.memory_id, "exercise rollback")
    assert _dump(path) == before
    with sqlite3.connect(path) as db:
        db.execute("DROP TRIGGER synthetic_failure")
    reopened = MemoryOrganism(path)
    reopened.delete(source.memory_id, "retry")
    assert reopened.require(child.memory_id).content is None
    assert reopened.require(first.memory_id) == first


def test_deleted_correction_keeps_content_free_receipt_on_retained_parent(tmp_path: Path) -> None:
    store = MemoryOrganism(tmp_path / "correction.db")
    parent = _record(store, "reading one")
    correction = store.correct(parent.memory_id, "reading two", "quoted: reading two", owner_id="f")
    store.delete(correction.memory_id, "withdraw correction")
    assert store.require(parent.memory_id).content == parent.content
    with sqlite3.connect(store.db_path) as db:
        (detail,) = db.execute(
            "SELECT detail_json FROM organism_events WHERE memory_id = ? AND event_type = ?",
            (parent.memory_id, "contradicted"),
        ).fetchone()
        assert json.loads(detail) == {"correction_id": correction.memory_id}


@pytest.mark.parametrize("operation", ["propose", "correct", "validate", "approve"])
def test_stale_writer_cannot_revive_deleted_lineage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    path = tmp_path / "writers.db"
    writer, deleter = MemoryOrganism(path), MemoryOrganism(path)
    root = _record(writer, "source")
    target = _candidate(writer, "derived", root)
    if operation == "approve":
        target = writer.validate(target.memory_id, passed=True, notes="")
    original_require = writer.require

    def stale_read(memory_id: str) -> OrganismMemory:
        snapshot = original_require(memory_id)
        deleter.delete(root.memory_id, "committed between the read and the write")
        return snapshot

    monkeypatch.setattr(writer, "require", stale_read)
    with pytest.raises(PromotionError):
        if operation == "propose":
            _candidate(writer, "stale proposal", target)
        elif operation == "correct":
            writer.correct(target.memory_id, "stale correction", "reason", owner_id="fixture")
        elif operation == "validate":
            writer.validate(target.memory_id, passed=True, notes="stale validation")
        else:
            writer.approve(target.memory_id, "stale approval")
    assert not deleter.export_owner("fixture")["memories"]
    assert deleter.retrieval_index_stats()["documents"] == 0
