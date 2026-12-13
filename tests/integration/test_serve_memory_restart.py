"""The installed `gaia serve` command opens both memory stores on restart."""

import re
import shutil
import sqlite3
import subprocess
import sysconfig
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest


@contextmanager
def _serve(cwd: Path, *options: str) -> Iterator[httpx.Client]:
    # Use the console script from the environment running pytest.
    gaia = shutil.which("gaia", path=sysconfig.get_path("scripts")) or shutil.which("gaia")
    assert gaia, "Install the project to exercise its gaia console script"
    log = cwd / "serve.log"
    with log.open("w") as stream, subprocess.Popen(
        [gaia, "serve", "--host", "127.0.0.1", "--port", "0", *options],
        cwd=cwd,
        stdout=stream,
        stderr=subprocess.STDOUT,
    ) as process:
        try:
            # Port zero lets the OS allocate a free port without a bind race.
            deadline = time.monotonic() + 20
            while process.poll() is None and time.monotonic() < deadline:
                match = re.search(r"Uvicorn running on (http://127\.0\.0\.1:\d+)", log.read_text())
                if match:
                    with httpx.Client(base_url=match[1], trust_env=False) as client:
                        yield client
                    return
                time.sleep(0.05)
            pytest.fail(f"gaia serve did not start:\n{log.read_text()}")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def test_serve_restores_scoped_and_fact_memory_together(tmp_path: Path) -> None:
    owner = {"owner_id": "ada"}
    note = {**owner, "scope": "project", "content": "άντληση καμπύλης"}
    query = {**owner, "query": note["content"]}
    fact = {**owner, "subject": "pump", "predicate": "uses", "object_value": "water"}
    with _serve(tmp_path) as first:
        first.post("/memory/consent/grant", json=owner).raise_for_status()
        written = first.post("/memory", json=note).raise_for_status().json()
        kept = first.post("/memory", json={**note, "scope": "user"}).raise_for_status().json()
        other = first.post("/memory", json={**note, "owner_id": "ben"}).raise_for_status().json()
        created = first.post("/memory/facts", json=fact).raise_for_status().json()
        deletion = first.post(
            "/memory/deletion-requests", json={**owner, "scope": "project", "reason": "obsolete"}
        ).raise_for_status().json()
        assert deletion["status"] == "pending"
        first.post("/memory/consent/revoke", json=owner).raise_for_status()

    phase4_db = tmp_path / ".gaia" / "phase4.sqlite3"
    fact_db = tmp_path / ".gaia" / "facts.sqlite3"
    assert phase4_db.is_file() and fact_db.is_file()
    # A different working directory ensures both overrides really select the original files.
    restart = tmp_path / "restart"
    restart.mkdir()
    with _serve(restart, "--phase4-db", str(phase4_db), "--fact-db", str(fact_db)) as second:
        status = second.get("/memory/status").raise_for_status().json()
        assert status["vector_index"] == "sqlite-hashed-ngram" and status["durable"] is True
        assert status["fact_store"] == "sqlite-facts" and status["fact_store_durable"] is True
        assert status["scores_calibrated"] is False
        assert status["consent_records"] == {"ada": "revoked"}
        assert status["pending_deletion_requests"] == 1
        assert status["indexed_documents"] == 3 and status["symbolic_facts"] == 1
        hits = second.post("/memory/recall", json=query).raise_for_status().json()
        assert {hit["record_id"] for hit in hits} == {written["record_id"], kept["record_id"]}
        assert all(hit["score_calibrated"] is False for hit in hits)
        assert all(hit["score"] == pytest.approx(1.0) for hit in hits)
        assert second.post("/memory", json=note).status_code == 403
        assert second.post("/memory/facts", json=fact).status_code == 403

        reviewed = second.post(
            f"/memory/deletion-requests/{deletion['request_id']}/review", json={"approve": True}
        ).raise_for_status().json()
        assert reviewed["status"] == "approved"
        assert second.get("/memory/review", params=owner).raise_for_status().json() == [kept]
        assert second.get("/memory/facts").raise_for_status().json() == [created]
        assert created["owner_id"] == "ada" and created["score_calibrated"] is False

    survivors = {(record["record_id"],) for record in (kept, other)}
    with sqlite3.connect(phase4_db) as db:
        assert set(db.execute("SELECT record_id FROM phase4_records")) == survivors
        assert set(db.execute("SELECT document_id FROM phase4_vectors")) == survivors
    with sqlite3.connect(fact_db) as db:
        assert list(db.execute("SELECT request_id, status FROM deletion_requests")) == [
            (deletion["request_id"], "approved")
        ]
        assert list(db.execute("SELECT fact_id FROM symbolic_facts")) == [(created["fact_id"],)]
