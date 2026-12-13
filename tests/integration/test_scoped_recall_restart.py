"""A second process must rank a scoped note from the same SQLite file."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from math import sqrt
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gaia.memory import MemoryManager, MemoryScope
from gaia.memory.indexer import (
    EMBEDDING_DIMENSIONS,
    SCORES_CALIBRATED,
    SQLITE_VECTOR_INDEX,
    simple_embedding,
)
from gaia.memory.sqlite_index import SQLiteVectorIndex
from gaia.server.app import create_app

NOTE = "Pump curve at 50 hertz stays on disk"
RELATED = "Spare pump seals in the workshop drawer"
UNRELATED = "Kitchen inventory for spare bolts"
OTHER_OWNER = "Pump curve for the other owner"

_CHILD = """
import json
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from gaia.server.app import create_app

db_path = Path(sys.argv[1])
out_path = Path(sys.argv[2])
client = TestClient(create_app(phase4_db=db_path))
recalled = client.post(
    "/memory/recall",
    json={"query": "pump curve", "owner_id": "local", "limit": 5},
)
status = client.get("/memory/status").json()
hits = recalled.json()
payload = {
    "pid": os.getpid(),
    "status_code": recalled.status_code,
    "hits": [
        {
            "rank": index,
            "record_id": hit["record_id"],
            "content": hit["content"],
            "score": hit["score"],
            "score_calibrated": hit["score_calibrated"],
        }
        for index, hit in enumerate(hits)
    ],
    "durable": status["durable"],
    "scores_calibrated": status["scores_calibrated"],
    "vector_index": status["vector_index"],
    "score_note": status["score_note"],
}
out_path.write_text(json.dumps(payload), encoding="utf-8")
"""


def test_scoped_recall_rank_survives_a_new_process(tmp_path: Path) -> None:
    db_path = tmp_path / "phase4.sqlite3"
    memory = MemoryManager(vector_store=SQLiteVectorIndex(db_path))
    kept = memory.remember(NOTE, MemoryScope.PROJECT, "local")
    memory.remember(RELATED, MemoryScope.SESSION, "local")
    memory.remember(UNRELATED, MemoryScope.USER, "local")
    memory.remember(OTHER_OWNER, MemoryScope.PROJECT, "other")
    matches = memory.recall("pump curve", "local")
    assert [record.content for record, _score in matches][0] == NOTE
    assert matches[0][0].record_id == kept.record_id
    parent_ids = [record.record_id for record, _score in matches]
    parent_scores = [score for _record, score in matches]
    parent_rank = parent_ids.index(kept.record_id)
    assert memory.status().durable is True
    assert memory.status().scores_calibrated is False
    assert isinstance(memory.vector_store, SQLiteVectorIndex)
    memory.vector_store.close()

    out_path = tmp_path / "recall.json"
    completed = subprocess.run(
        [sys.executable, "-c", _CHILD, str(db_path), str(out_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(out_path.read_text(encoding="utf-8"))

    assert payload["pid"] != os.getpid()
    assert payload["status_code"] == 200
    hits = payload["hits"]
    assert [hit["record_id"] for hit in hits] == parent_ids
    assert [hit["rank"] for hit in hits] == list(range(len(parent_ids)))
    winner = hits[parent_rank]
    assert winner["content"] == NOTE
    assert winner["rank"] == parent_rank
    assert winner["score"] == pytest.approx(parent_scores[parent_rank])
    assert winner["score_calibrated"] is False
    assert winner["score_calibrated"] is SCORES_CALIBRATED
    assert all(hit["score_calibrated"] is False for hit in hits)
    assert OTHER_OWNER not in [hit["content"] for hit in hits]
    assert payload["durable"] is True
    assert payload["scores_calibrated"] is False
    assert payload["vector_index"] == SQLITE_VECTOR_INDEX
    assert "uncalibrated" in payload["score_note"]


# The index used this ASCII tokenizer before Unicode letters and digits were
# included. Non-ASCII text produced no tokens. Mixed text such as "café" was
# hashed from the ASCII run only, so its stored vector is not the current one.
_LEGACY_ASCII_TOKEN = re.compile(r"[a-z0-9]+")
_LEGACY_CREATED_AT = "2026-05-01T00:00:00+00:00"
_LEGACY_NOTES: tuple[dict[str, str], ...] = (
    {
        "record_id": "legacy-unicode",
        "scope": "project",
        "owner_id": "local",
        "content": "άντληση καμπύλης",
        "label": "unicode",
    },
    {
        "record_id": "legacy-mixed",
        "scope": "session",
        "owner_id": "local",
        "content": "café pump",
        "label": "mixed",
    },
    {
        "record_id": "legacy-ascii",
        "scope": "user",
        "owner_id": "local",
        "content": "Pump curve at 50 hertz",
        "label": "ascii",
    },
)

_REOPEN_CHILD = """
import json
import os
import sqlite3
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from gaia.server.app import create_app

db_path = Path(sys.argv[1])
out_path = Path(sys.argv[2])
client = TestClient(create_app(phase4_db=db_path))
connection = sqlite3.connect(db_path)
connection.row_factory = sqlite3.Row
records = [
    {
        "record_id": str(row["record_id"]),
        "scope": str(row["scope"]),
        "owner_id": str(row["owner_id"]),
        "content": str(row["content"]),
        "metadata_json": str(row["metadata_json"]),
        "created_at": str(row["created_at"]),
    }
    for row in connection.execute(
        "SELECT record_id, scope, owner_id, content, metadata_json, created_at "
        "FROM phase4_records ORDER BY record_id"
    )
]
vectors = [
    {
        "document_id": str(row["document_id"]),
        "text": str(row["text"]),
        "embedding_json": str(row["embedding_json"]),
        "metadata_json": str(row["metadata_json"]),
    }
    for row in connection.execute(
        "SELECT document_id, text, embedding_json, metadata_json "
        "FROM phase4_vectors ORDER BY document_id"
    )
]
connection.close()
recalls = []
for record in records:
    response = client.post(
        "/memory/recall",
        json={
            "query": record["content"],
            "owner_id": record["owner_id"],
            "limit": 5,
        },
    )
    hits = response.json()
    recalls.append(
        {
            "query": record["content"],
            "status_code": response.status_code,
            "hits": [
                {
                    "rank": index,
                    "record_id": hit["record_id"],
                    "scope": hit["scope"],
                    "owner_id": hit["owner_id"],
                    "content": hit["content"],
                    "score": hit["score"],
                    "score_calibrated": hit["score_calibrated"],
                }
                for index, hit in enumerate(hits)
            ],
        }
    )
status = client.get("/memory/status").json()
payload = {
    "pid": os.getpid(),
    "records": records,
    "vectors": vectors,
    "recalls": recalls,
    "durable": status["durable"],
    "scores_calibrated": status["scores_calibrated"],
    "vector_index": status["vector_index"],
    "score_note": status["score_note"],
}
out_path.write_text(json.dumps(payload), encoding="utf-8")
"""


def _legacy_ascii_embedding(text: str, dimensions: int = EMBEDDING_DIMENSIONS) -> list[float]:
    """Embed with the older ``[a-z0-9]`` tokenizer, not the current one."""
    vector = [0.0] * dimensions
    tokens = [token for token in _LEGACY_ASCII_TOKEN.findall(text.lower()) if len(token) >= 2]
    features: list[str] = []
    for token in tokens:
        features.append(f"w:{token}")
        if len(token) < 3:
            continue
        for index in range(len(token) - 2):
            features.append(f"g:{token[index : index + 3]}")
    for feature in features:
        digest = hashlib.blake2s(feature.encode("utf-8"), digest_size=4).digest()
        bucket = int.from_bytes(digest, "little") % dimensions
        vector[bucket] += 1.0
    norm = sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]


def _legacy_metadata(note: dict[str, str]) -> dict[str, Any]:
    return {"index": True, "label": note["label"]}


def _legacy_vector_metadata(note: dict[str, str]) -> dict[str, Any]:
    return {
        **_legacy_metadata(note),
        "owner_id": note["owner_id"],
        "record_id": note["record_id"],
        "scope": note["scope"],
    }


def _write_legacy_ascii_index(db_path: Path) -> dict[str, str]:
    """Store notes with the old tokenizer. Return each document's embedding text.

    The ASCII note is serialized without spaces after separators. A later
    rewrite that only re-dumps the same floats would change those bytes.
    """
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE phase4_records (
                record_id TEXT PRIMARY KEY,
                scope TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE phase4_vectors (
                document_id TEXT PRIMARY KEY,
                text TEXT NOT NULL,
                embedding_json TEXT NOT NULL,
                metadata_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_phase4_records_owner
            ON phase4_records (owner_id, scope)
            """
        )
        stored: dict[str, str] = {}
        for note in _LEGACY_NOTES:
            embedding = _legacy_ascii_embedding(note["content"])
            if note["record_id"] == "legacy-ascii":
                embedding_json = json.dumps(embedding, separators=(",", ":"))
            else:
                embedding_json = json.dumps(embedding)
            stored[note["record_id"]] = embedding_json
            connection.execute(
                """
                INSERT INTO phase4_records (
                    record_id, scope, owner_id, content, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    note["record_id"],
                    note["scope"],
                    note["owner_id"],
                    note["content"],
                    json.dumps(_legacy_metadata(note), sort_keys=True),
                    _LEGACY_CREATED_AT,
                ),
            )
            connection.execute(
                """
                INSERT INTO phase4_vectors (
                    document_id, text, embedding_json, metadata_json
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    note["record_id"],
                    note["content"],
                    embedding_json,
                    json.dumps(_legacy_vector_metadata(note), sort_keys=True),
                ),
            )
    return stored


def _read_vector_blobs(db_path: Path) -> dict[str, str]:
    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute(
            "SELECT document_id, embedding_json FROM phase4_vectors ORDER BY document_id"
        ).fetchall()
    finally:
        connection.close()
    return {str(document_id): str(embedding_json) for document_id, embedding_json in rows}


def _open_legacy_index(db_path: Path, out_path: Path) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "-c", _REOPEN_CHILD, str(db_path), str(out_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    loaded: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8"))
    return loaded


def _assert_legacy_recall(payload: dict[str, Any], parent_pid: int) -> None:
    assert payload["pid"] != parent_pid
    assert payload["durable"] is True
    assert payload["scores_calibrated"] is False
    assert payload["scores_calibrated"] is SCORES_CALIBRATED
    assert payload["vector_index"] == SQLITE_VECTOR_INDEX
    assert "uncalibrated" in payload["score_note"]
    records = payload["records"]
    vectors = payload["vectors"]
    assert isinstance(records, list)
    assert isinstance(vectors, list)
    assert len(records) == len(_LEGACY_NOTES)
    assert len(vectors) == len(_LEGACY_NOTES)
    assert len({record["record_id"] for record in records}) == len(_LEGACY_NOTES)
    assert [vector["document_id"] for vector in vectors] == sorted(
        note["record_id"] for note in _LEGACY_NOTES
    )
    by_id = {record["record_id"]: record for record in records}
    vector_by_id = {vector["document_id"]: vector for vector in vectors}
    for note in _LEGACY_NOTES:
        record = by_id[note["record_id"]]
        vector = vector_by_id[note["record_id"]]
        assert record["scope"] == note["scope"]
        assert record["owner_id"] == note["owner_id"]
        assert record["content"] == note["content"]
        assert record["created_at"] == _LEGACY_CREATED_AT
        assert json.loads(record["metadata_json"]) == _legacy_metadata(note)
        assert vector["text"] == note["content"]
        assert json.loads(vector["metadata_json"]) == _legacy_vector_metadata(note)
        assert json.loads(vector["embedding_json"]) == simple_embedding(note["content"])
    recalls = {item["query"]: item for item in payload["recalls"]}
    for note in _LEGACY_NOTES:
        item = recalls[note["content"]]
        assert item["status_code"] == 200
        hits = item["hits"]
        assert hits[0]["rank"] == 0
        assert hits[0]["record_id"] == note["record_id"]
        assert hits[0]["content"] == note["content"]
        assert hits[0]["scope"] == note["scope"]
        assert hits[0]["owner_id"] == note["owner_id"]
        assert hits[0]["score"] == pytest.approx(1.0)
        assert hits[0]["score_calibrated"] is False
        assert hits[0]["score_calibrated"] is SCORES_CALIBRATED
        assert all(hit["score_calibrated"] is False for hit in hits)


def test_legacy_ascii_vectors_upgrade_when_the_index_opens(tmp_path: Path) -> None:
    unicode_note = _LEGACY_NOTES[0]["content"]
    mixed_note = _LEGACY_NOTES[1]["content"]
    ascii_note = _LEGACY_NOTES[2]["content"]
    assert _legacy_ascii_embedding(unicode_note) == [0.0] * EMBEDDING_DIMENSIONS
    assert _legacy_ascii_embedding(mixed_note) != simple_embedding(mixed_note)
    assert _legacy_ascii_embedding(ascii_note) == simple_embedding(ascii_note)

    db_path = tmp_path / "phase4.sqlite3"
    original_blobs = _write_legacy_ascii_index(db_path)
    assert _read_vector_blobs(db_path) == original_blobs
    assert json.loads(original_blobs["legacy-unicode"]) == [0.0] * EMBEDDING_DIMENSIONS
    assert "," in original_blobs["legacy-ascii"]
    assert ", " not in original_blobs["legacy-ascii"]

    first = _open_legacy_index(db_path, tmp_path / "first-open.json")
    _assert_legacy_recall(first, os.getpid())
    after_first = _read_vector_blobs(db_path)
    assert after_first["legacy-ascii"] == original_blobs["legacy-ascii"]
    assert after_first["legacy-unicode"] != original_blobs["legacy-unicode"]
    assert after_first["legacy-mixed"] != original_blobs["legacy-mixed"]

    second = _open_legacy_index(db_path, tmp_path / "second-open.json")
    _assert_legacy_recall(second, os.getpid())
    assert second["pid"] != first["pid"]
    assert _read_vector_blobs(db_path) == after_first
    assert [
        (item["query"], [(hit["record_id"], hit["rank"], hit["score"]) for hit in item["hits"]])
        for item in second["recalls"]
    ] == [
        (item["query"], [(hit["record_id"], hit["rank"], hit["score"]) for hit in item["hits"]])
        for item in first["recalls"]
    ]
    assert second["records"] == first["records"]
    assert [vector["document_id"] for vector in second["vectors"]] == [
        vector["document_id"] for vector in first["vectors"]
    ]


_BOTH_STORES_CHILD = """
import json
import os
import sqlite3
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from gaia.server.app import create_app

root = Path(sys.argv[1])
out_path = Path(sys.argv[2])
phase4_db = root / "phase4.sqlite3"
fact_db = root / "facts.sqlite3"
app = create_app(phase4_db=phase4_db, fact_db=fact_db)
client = TestClient(app)
recalled = client.post(
    "/memory/recall",
    json={"query": "pump curve", "owner_id": "local", "limit": 5},
)
status = client.get("/memory/status")
blocked = client.post(
    "/memory/facts",
    json={
        "subject": "quartz",
        "predicate": "stores",
        "object_value": "secret",
        "owner_id": "revoked-owner",
    },
)
facts = client.get("/memory/facts")
memory = app.state.services.memory
deletions = [
    {
        "request_id": request.request_id,
        "status": request.status.value,
        "owner_id": request.owner_id,
    }
    for request in memory.deletion_requests.values()
]


def _count(path: Path, sql: str) -> int:
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(sql).fetchone()
    finally:
        connection.close()
    assert row is not None
    return int(row[0])


hits = recalled.json()
payload = {
    "pid": os.getpid(),
    "recall_status": recalled.status_code,
    "hits": [
        {
            "rank": index,
            "record_id": hit["record_id"],
            "content": hit["content"],
            "score": hit["score"],
            "score_calibrated": hit["score_calibrated"],
        }
        for index, hit in enumerate(hits)
    ],
    "facts_status": facts.status_code,
    "facts": facts.json(),
    "status": status.json(),
    "blocked_status": blocked.status_code,
    "blocked_detail": blocked.json()["detail"],
    "deletions": deletions,
    "phase4_records": _count(phase4_db, "SELECT COUNT(*) FROM phase4_records"),
    "phase4_vectors": _count(phase4_db, "SELECT COUNT(*) FROM phase4_vectors"),
    "symbolic_facts": _count(fact_db, "SELECT COUNT(*) FROM symbolic_facts"),
    "deletion_rows": _count(fact_db, "SELECT COUNT(*) FROM deletion_requests"),
}
out_path.write_text(json.dumps(payload), encoding="utf-8")
"""


def test_scoped_recall_and_facts_survive_a_new_process(tmp_path: Path) -> None:
    phase4_db = tmp_path / "phase4.sqlite3"
    fact_db = tmp_path / "facts.sqlite3"
    assert phase4_db.parent == fact_db.parent
    client = TestClient(create_app(phase4_db=phase4_db, fact_db=fact_db))

    assert client.post("/memory/consent/grant", json={"owner_id": "local"}).status_code == 200
    written = client.post(
        "/memory",
        json={"content": NOTE, "scope": "project", "owner_id": "local"},
    )
    other = client.post(
        "/memory",
        json={"content": UNRELATED, "scope": "user", "owner_id": "local"},
    )
    created = client.post(
        "/memory/facts",
        json={
            "subject": "pump",
            "predicate": "stores",
            "object_value": "curve-note",
            "confidence": 0.4,
            "owner_id": "local",
        },
    )
    revoked = client.post("/memory/consent/revoke", json={"owner_id": "revoked-owner"})
    deletion = client.post(
        "/memory/deletion-requests",
        json={"owner_id": "local", "scope": "project", "reason": "stale bench note"},
    )
    recalled = client.post(
        "/memory/recall",
        json={"query": "pump curve", "owner_id": "local", "limit": 5},
    )

    assert written.status_code == 200
    assert other.status_code == 200
    assert created.status_code == 200
    assert created.json()["owner_id"] == "local"
    assert created.json()["score_calibrated"] is False
    assert revoked.status_code == 200
    assert deletion.status_code == 200
    assert deletion.json()["status"] == "pending"
    assert recalled.status_code == 200
    record_id = written.json()["record_id"]
    fact_id = created.json()["fact_id"]
    request_id = deletion.json()["request_id"]
    parent_hits = recalled.json()
    parent_ids = [hit["record_id"] for hit in parent_hits]
    parent_rank = parent_ids.index(record_id)
    parent_score = parent_hits[parent_rank]["score"]

    out_path = tmp_path / "both-stores.json"
    completed = subprocess.run(
        [sys.executable, "-c", _BOTH_STORES_CHILD, str(tmp_path), str(out_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(out_path.read_text(encoding="utf-8"))

    assert payload["pid"] != os.getpid()
    assert payload["recall_status"] == 200
    hits = payload["hits"]
    assert [hit["record_id"] for hit in hits] == parent_ids
    assert len({hit["record_id"] for hit in hits}) == len(hits)
    winner = hits[parent_rank]
    assert winner["rank"] == parent_rank
    assert winner["content"] == NOTE
    assert winner["score"] == pytest.approx(parent_score)
    assert winner["score_calibrated"] is False
    assert winner["score_calibrated"] is SCORES_CALIBRATED
    assert all(hit["score_calibrated"] is False for hit in hits)
    assert payload["facts_status"] == 200
    assert [fact["fact_id"] for fact in payload["facts"]] == [fact_id]
    assert payload["facts"][0]["owner_id"] == "local"
    assert payload["facts"][0]["score_calibrated"] is False
    assert payload["facts"][0]["object_value"] == "curve-note"
    status = payload["status"]
    assert status["consent_records"]["local"] == "granted"
    assert status["consent_records"]["revoked-owner"] == "revoked"
    assert status["scores_calibrated"] is False
    assert status["durable"] is True
    assert status["vector_index"] == SQLITE_VECTOR_INDEX
    assert status["fact_store"] == "sqlite-facts"
    assert status["fact_store_durable"] is True
    assert payload["deletions"] == [
        {"request_id": request_id, "status": "pending", "owner_id": "local"}
    ]
    assert payload["blocked_status"] == 403
    assert payload["blocked_detail"] == "memory consent revoked for owner: revoked-owner"
    assert payload["phase4_records"] == 2
    assert payload["phase4_vectors"] == 2
    assert payload["symbolic_facts"] == 1
    assert payload["deletion_rows"] == 1
