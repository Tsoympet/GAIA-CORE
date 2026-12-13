"""Phase 4 symbolic citations: real claims and sources, never automatic validation."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from gaia.memory import MemoryConsent, MemoryManager
from gaia.memory.sqlite_graph import SQLiteFactGraph
from gaia.memory.symbolic import EvidenceConflict, FactEvidence
from tests.integration.test_serve_memory_restart import _serve


def _manager(path: Path | None) -> MemoryManager:
    return MemoryManager(fact_graph=SQLiteFactGraph(path) if path is not None else None)


@pytest.mark.parametrize("durable", [False, True], ids=["process", "sqlite"])
def test_citation_and_dispute_are_explicit_and_owner_scoped(tmp_path: Path, durable: bool) -> None:
    path = tmp_path / "facts" if durable else None
    writer = _manager(path)
    reader = _manager(path) if durable else writer  # started before the first write
    a = writer.add_fact("valve", "position", "open", 0.6, "ada")
    b = writer.add_fact("valve", "position", "closed", 0.7, "ada")
    foreign = writer.add_fact("valve", "position", "closed", 0.9, "ben")
    before = reader.fact_provenance("ada", a.fact_id)
    assert before.supporting == before.challenging == ()
    assert before.validation_state == "unverified" and not before.disputed

    def submit(i: int) -> FactEvidence:
        manager = reader if i % 2 else writer
        return manager.cite_fact("ada", b.fact_id, "bench-7", "log:7", "  fermé ✓\n", a.fact_id)

    with ThreadPoolExecutor(max_workers=4) as executor:
        receipts = list(executor.map(submit, range(8)))
    receipt = receipts[0]
    assert {item.recorded_at for item in receipts} == {receipt.recorded_at}
    assert receipt.excerpt == "  fermé ✓\n"
    support = writer.cite_fact("ada", a.fact_id, "bench-7", "log:6", "open at inspection")
    left = writer.fact_provenance("ada", a.fact_id)
    right = writer.fact_provenance("ada", b.fact_id)
    assert left.supporting == (support,) and left.challenging == (receipt,)
    assert right.supporting == (receipt,) and right.challenging == ()
    assert left.disputed and right.disputed
    assert left.validation_state == right.validation_state == "unverified"
    assert reader.list_facts("ada") == [a, b]
    assert reader.list_facts("ben") == [foreign]
    reader.cite_fact("ben", foreign.fact_id, "bench-7", "log:8", "support only")
    assert not reader.fact_provenance("ben", foreign.fact_id).disputed
    with pytest.raises(KeyError):
        reader.fact_provenance("ben", b.fact_id)
    with pytest.raises(KeyError):
        reader.cite_fact("ben", b.fact_id, "x", "s", "q")
    for bad in (foreign.fact_id, "nonexistent"):
        with pytest.raises(KeyError):
            reader.cite_fact("ada", b.fact_id, "x", "s", "q", bad)
    with pytest.raises(ValueError, match="itself"):
        reader.cite_fact("ada", a.fact_id, "x", "s", "q", a.fact_id)
    with pytest.raises(ValueError, match="nonempty"):
        reader.cite_fact("ada", a.fact_id, "x", "   ", "q")
    with pytest.raises(EvidenceConflict):
        reader.cite_fact("ada", b.fact_id, "bench-7", "log:7", "changed quote", a.fact_id)
    with pytest.raises(EvidenceConflict):
        reader.cite_fact("ada", b.fact_id, "bench-7", "log:7", receipt.excerpt)
    save = writer.fact_graph.save_fact if writer.fact_graph else writer.symbolic.add
    for pinned in (a, b):
        with pytest.raises(EvidenceConflict):
            save(replace(pinned, object="rewritten"))
    with pytest.raises(EvidenceConflict):
        save(replace(foreign, owner_id="ada"))
    writer.revoke_consent("ada")
    with pytest.raises(PermissionError):
        submit(1)  # revocation blocks replays too
    with pytest.raises(PermissionError):
        reader.add_fact("valve", "position", "unknown", owner_id="ada")
    assert reader.fact_provenance("ada", b.fact_id) == right
    assert reader.status().symbolic_facts == 3
    assert reader.status().consent_records == {"ada": "revoked"}
    reader.grant_consent("ada")
    assert writer.cite_fact("ada", a.fact_id, "bench-7", "log:6", support.excerpt) == support
    if not durable:
        with pytest.raises(KeyError):
            _manager(None).fact_provenance("ada", b.fact_id)


def test_revocation_between_manager_precheck_and_transaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "facts"
    writer = _manager(path)
    revoker = _manager(path)
    fact = writer.add_fact("v", "reads", "2", owner_id="ada")
    graph = writer.fact_graph
    assert graph
    current = graph.owner_consent

    def revoke_after_read(owner_id: str) -> str | None:
        seen = current(owner_id)
        revoker.revoke_consent(owner_id)
        return seen

    monkeypatch.setattr(graph, "owner_consent", revoke_after_read)
    with pytest.raises(PermissionError):
        writer.cite_fact("ada", fact.fact_id, "k", "gauge", "2")
    revoker.grant_consent("ada")
    with pytest.raises(PermissionError):
        writer.add_fact("v", "reads", "4", owner_id="ada")
    assert revoker.list_facts("ada") == [fact]
    assert not revoker.fact_provenance("ada", fact.fact_id).supporting


def test_failed_writes_do_not_publish_or_poison_a_retry(tmp_path: Path) -> None:
    path = tmp_path / "facts"
    m = _manager(path)
    m.grant_consent("ada")
    a = m.add_fact("v", "reads", "2", owner_id="ada")
    b = m.add_fact("v", "reads", "3", owner_id="ada")
    with sqlite3.connect(path) as db:
        for table, op in (
            ("fact_evidence", "INSERT"),
            ("symbolic_facts", "INSERT"),
            ("memory_consent", "UPDATE"),
        ):
            db.execute(f"""CREATE TRIGGER stop_{table} AFTER {op} ON {table} BEGIN
                           SELECT RAISE(FAIL, 'test failure after write'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="after write"):
        m.revoke_consent("ada")
    with pytest.raises(sqlite3.IntegrityError, match="after write"):
        m.add_fact("v", "reads", "x", owner_id="ada")
    with pytest.raises(sqlite3.IntegrityError, match="after write"):
        m.cite_fact("ada", a.fact_id, "k", "gauge", "2", b.fact_id)
    assert m.consent == {"ada": MemoryConsent.GRANTED}
    assert list(m.symbolic.facts.values()) == [a, b]
    for manager in (m, _manager(path)):
        assert manager.status().consent_records == {"ada": "granted"}
        assert manager.list_facts("ada") == [a, b]
        assert not manager.fact_provenance("ada", a.fact_id).supporting
        assert not manager.fact_provenance("ada", b.fact_id).disputed
    with sqlite3.connect(path) as db:
        db.execute("DROP TRIGGER stop_fact_evidence")
    receipt = m.cite_fact("ada", a.fact_id, "k", "gauge", "2", b.fact_id)
    assert _manager(path).fact_provenance("ada", b.fact_id).challenging == (receipt,)


def test_legacy_rows_are_not_claimed_or_given_fabricated_evidence(tmp_path: Path) -> None:
    path = tmp_path / "old-facts"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE symbolic_facts (
            fact_id TEXT PRIMARY KEY, subject TEXT, predicate TEXT, object TEXT, confidence REAL,
            metadata_json TEXT, created_at TEXT)""")
        db.execute("""INSERT INTO symbolic_facts VALUES (
            'old', 'valve', 'position', 'open', 0.99, '{"validated": true}',
            '2025-01-01T00:00:00+00:00')""")
    m = _manager(path)
    (old,) = m.list_facts()
    assert old.owner_id is None and old.metadata == {"validated": True}
    assert m.list_facts("default") == []
    assert m.fact_graph is not None
    with pytest.raises(EvidenceConflict):
        m.fact_graph.save_fact(replace(old, owner_id="default"))
    with pytest.raises(KeyError):
        m.cite_fact("default", old.fact_id, "key", "legacy", "unknown")
    with pytest.raises(KeyError):
        m.fact_provenance("default", old.fact_id)
    # Also exercise a pre-citation file from the schema which already had owner_id.
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE fact_evidence")
        db.execute("UPDATE symbolic_facts SET owner_id = 'ada' WHERE fact_id = 'old'")
    reopened = _manager(path)
    review = reopened.fact_provenance("ada", old.fact_id)
    assert review.supporting == review.challenging == ()
    assert not review.disputed and review.validation_state == "unverified"
    assert reopened.list_facts("ada")[0].confidence == 0.99


def test_real_serve_reopens_fact_receipts_and_explicit_disputes(tmp_path: Path) -> None:
    path = tmp_path / "chosen-facts.sqlite3"
    owner = {"owner_id": "ada"}
    other = {"owner_id": "ben"}
    claim = {**owner, "subject": "valve", "predicate": "position", "object_value": "open"}
    with _serve(tmp_path, "--fact-db", str(path)) as first:
        a = first.post("/memory/facts", json=claim).raise_for_status().json()
        b = first.post("/memory/facts", json={**claim, "object_value": "closed"}).json()
        foreign = first.post("/memory/facts", json={**claim, **other}).json()
        endpoint = f"/memory/facts/{b['fact_id']}/evidence"
        citation = {
            **owner,
            "evidence_id": "bench-7",
            "source_ref": "log:7",
            "excerpt": "fermé ✓",
            "contradicts_fact_id": a["fact_id"],
        }
        receipt = first.post(endpoint, json=citation).raise_for_status().json()
        assert receipt["fact_id"] == b["fact_id"]
        assert receipt["recorded_at"] and receipt["excerpt"] == citation["excerpt"]
        assert first.post(endpoint, json={**citation, "excerpt": "rewritten"}).status_code == 409
        assert first.post(endpoint, json={**citation, "validated": True}).status_code == 422
        bad = first.post(endpoint, json={**citation, "contradicts_fact_id": foreign["fact_id"]})
        missing = first.post(endpoint, json={**citation, "contradicts_fact_id": "missing"})
        assert bad.status_code == missing.status_code == 404 and bad.json() == missing.json()
        first.post("/memory/consent/revoke", json=owner).raise_for_status()

    restart = tmp_path / "fresh-cwd"
    restart.mkdir()
    with _serve(restart, "--fact-db", str(path)) as second:

        def view(fact_id: str) -> str:
            return f"/memory/facts/{fact_id}/provenance"

        assert second.post(endpoint, json=citation).status_code == 403
        for fact, supporting, challenging in ((a, [], [receipt]), (b, [receipt], [])):
            review = second.get(view(fact["fact_id"]), params=owner).raise_for_status().json()
            assert review == {
                **owner,
                "fact_id": fact["fact_id"],
                "supporting": supporting,
                "challenging": challenging,
                "disputed": True,
                "validation_state": "unverified",
            }
            assert second.get(view(fact["fact_id"]), params=other).status_code == 404
        assert second.get("/memory/facts", params=owner).json() == [a, b]
        assert second.get("/memory/facts", params=other).json() == [foreign]
        second.post("/memory/consent/grant", json=owner).raise_for_status()
        assert second.post(endpoint, json=citation).raise_for_status().json() == receipt
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM fact_evidence").fetchone() == (1,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
