"""Exercise the workspace/project contract via HTTP, including old and reopened databases."""

import json
import multiprocessing
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from httpx import Response

from gaia.server import create_app
from gaia.workspaces import SQLiteWorkspaceStore

REQUIREMENT = {"kind": "requirement", "title": "Pump seal", "acceptance": "90% efficiency"}
DECISION = {
    "kind": "decision",
    "title": "Use ceramic",
    "description": "Pump seal fallback",
    "rationale": "Avoid trace_id collisions",
}
EVIDENCE = {"kind": "evidence", "title": "Bench run", "source": "TraceXid: LabBook 90A"}


def _client(db: Path) -> TestClient:
    app = create_app()
    app.state.services.workspaces = SQLiteWorkspaceStore(db)
    return TestClient(app)


def _ok(response: Response) -> dict | list:
    assert response.status_code == 200, f"{response.request.url}: {response.text}"
    return response.json()


def _workspace(client: TestClient, name: str = "Bench") -> str:
    ws = _ok(client.post("/workspaces", json={"name": name}))
    return f"/workspaces/{ws['workspace_id']}/project"


def _operation(content: dict[str, str], **fields: int) -> dict[str, Any]:
    return {"operation_id": str(uuid4()), "content": content, **fields}


def _create(client: TestClient, base: str, content: dict[str, str]) -> dict[str, Any]:
    result = _ok(client.post(f"{base}/records", json=_operation(content)))
    assert result["workspace_id"] == base.split("/")[2]
    assert result["record_id"]
    assert result["revision"] == 1
    assert result["content"] == {"description": "", **content}
    assert datetime.fromisoformat(result["updated_at"]) >= datetime.fromisoformat(
        result["created_at"]
    )
    return result


def _edge(source: dict, relation: str, target: dict) -> dict[str, str]:
    return {
        "source_id": source["record_id"],
        "relation": relation,
        "target_id": target["record_id"],
    }


def test_legacy_workspace_migrates_without_changing_its_descriptor(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    wid = str(uuid4())
    metadata = {"phase": 4, "tags": ["α", "offline"], "options": {"archived": False}}
    descriptor = {
        "workspace_id": wid,
        "name": "Legacy",
        "description": "Field",
        "metadata": metadata,
    }
    created, updated = "2024-01-03T02:01:00+00:00", "2024-05-04T03:02:01+00:00"
    # This is the shipped pre-project schema; only the setup uses SQL.
    with sqlite3.connect(db) as connection:
        connection.execute(
            """CREATE TABLE workspaces (
                workspace_id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
                metadata_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            "INSERT INTO workspaces VALUES (?, ?, ?, ?, ?, ?)",
            (wid, "Legacy", "Field", json.dumps(metadata), created, updated),
        )

    url = f"/workspaces/{wid}"
    with _client(db) as client:
        legacy = _ok(client.get(url))
        assert {k: legacy[k] for k in descriptor} == descriptor
        assert datetime.fromisoformat(legacy["created_at"]) == datetime.fromisoformat(created)
        assert datetime.fromisoformat(legacy["updated_at"]) == datetime.fromisoformat(updated)
        assert _ok(client.get("/workspaces")) == [legacy]
        assert _ok(client.post("/workspaces", json=descriptor)) == legacy
        conflict = client.post("/workspaces", json={**descriptor, "metadata": {"phase": 5}})
        assert conflict.status_code == 409
        assert _ok(client.get(url)) == legacy
        assert _ok(client.get(f"{url}/project/history")) == []
        record = _create(client, f"{url}/project", REQUIREMENT)
        # A legacy caller can still omit both the ID and optional fields.
        new = _ok(client.post("/workspaces", json={"name": "New"}))
        assert new["workspace_id"] != wid and new["description"] == "" and new["metadata"] == {}
    with _client(db) as reopened:
        assert _ok(reopened.get(f"{url}/project/records")) == [record]
        workspaces = _ok(reopened.get("/workspaces"))
        assert len(workspaces) == 2 and new in workspaces
        assert _ok(reopened.get(url))["metadata"] == metadata
        assert _ok(reopened.get("/workspaces/status"))["data"]["workspace_count"] == 2


def test_typed_records_query_incident_links_and_cursor_history(tmp_path: Path) -> None:
    with _client(tmp_path / "project.db") as client:
        base = _workspace(client)
        records, history = f"{base}/records", f"{base}/history"
        req, dec, ev = [
            _create(client, base, content) for content in (REQUIREMENT, DECISION, EVIDENCE)
        ]

        def hits(**params: str | int) -> list:
            return _ok(client.get(records, params=params))

        for query, matching in [
            ("Mp Sea", [req, dec]),  # title and description
            ("FICIEN", [req]),
            ("COLLIS", [dec]),
            ("bboo", [ev]),  # all specialized fields
            ("90%", [req]),
            ("trace_id", [dec]),
            ("absent", []),  # literal substring, not LIKE
        ]:
            assert sorted(r["record_id"] for r in hits(q=query)) == sorted(
                r["record_id"] for r in matching
            )
        assert hits(q="pump", kind="decision") == [dec]
        assert hits(q="labbook", kind="requirement") == []
        assert hits(q="pump", limit=1) + hits(q="pump", offset=1, limit=1) == hits(q="pump")

        edges = [
            _edge(dec, "addresses", req),
            _edge(ev, "supports", dec),
            _edge(ev, "supports", req),
        ]
        links = [_ok(client.post(f"{base}/links", json=edge)) for edge in edges]
        for link, edge in zip(links, edges, strict=True):
            assert {k: link[k] for k in edge} == edge
            datetime.fromisoformat(link["created_at"])

        events = _ok(client.get(history))
        seqs = [e["sequence"] for e in events]
        assert all(type(seq) is int for seq in seqs)
        assert seqs == sorted(set(seqs), reverse=True)
        assert [(e["action"], e["record"], e["link"]) for e in events] == [
            *(("linked", None, link) for link in reversed(links)),
            *(("created", record, None) for record in (ev, dec, req)),
        ]
        for event in events:
            datetime.fromisoformat(event["at"])
        for record in (req, dec, ev):
            rid = record["record_id"]
            inspection = _ok(client.get(f"{records}/{rid}"))
            assert inspection["record"] == record
            incident = [link for link in links if rid in (link["source_id"], link["target_id"])]
            assert len(inspection["links"]) == len(incident)
            assert all(link in inspection["links"] for link in incident)
            assert _ok(client.get(history, params={"record_id": rid})) == [
                e for e in events if e["link"] in incident or e["record"] == record
            ]

        first = _ok(client.get(history, params={"limit": 2}))
        assert first == events[:2]
        _create(client, base, {**EVIDENCE, "title": "Newer than first page"})
        second = _ok(client.get(history, params={"limit": 2, "before": first[-1]["sequence"]}))
        last = _ok(client.get(history, params={"before": second[-1]["sequence"]}))
        assert first + second + last == events
        assert _ok(client.get(history, params={"before": last[-1]["sequence"]})) == []


def test_invalid_types_relations_and_scopes_do_not_mutate_either_workspace(tmp_path: Path) -> None:
    with _client(tmp_path / "scoped.db") as client:
        base, other = _workspace(client), _workspace(client, "Isolated")
        missing = f"/workspaces/{uuid4()}/project"
        req, dec, ev = [_create(client, base, c) for c in (REQUIREMENT, DECISION, EVIDENCE)]
        foreign = _create(client, other, {**REQUIREMENT, "title": "foreign only"})
        histories = [_ok(client.get(f"{p}/history")) for p in (base, other)]
        assert [e["record"] for e in histories[0]] == [ev, dec, req]
        assert [e["record"] for e in histories[1]] == [foreign]

        for content, field in [
            (REQUIREMENT, "acceptance"),
            (DECISION, "rationale"),
            (EVIDENCE, "source"),
        ]:
            for bad in [
                {k: v for k, v in content.items() if k != field},
                {**content, field: " \t"},
                {**content, field: 42},
            ]:
                assert client.post(f"{base}/records", json=_operation(bad)).status_code == 422
        invalid = _operation({**DECISION, "kind": "milestone"})
        assert client.post(f"{base}/records", json=invalid).status_code == 422
        for edge in [
            _edge(req, "addresses", dec),
            _edge(dec, "supports", req),
            _edge(ev, "supports", ev),
            _edge(ev, "addresses", req),
            _edge(dec, "unrelated", req),
        ]:
            assert client.post(f"{base}/links", json=edge).status_code == 422

        rid, fid = req["record_id"], foreign["record_id"]
        missing_record = {"record_id": str(uuid4())}
        for p, edge in [
            (base, _edge(dec, "addresses", foreign)),
            (other, _edge(dec, "addresses", foreign)),
            (base, _edge(dec, "addresses", missing_record)),
            (base, _edge(missing_record, "addresses", req)),
        ]:
            assert client.post(f"{p}/links", json=edge).status_code == 404
        assert _ok(client.get(f"{base}/records", params={"q": "foreign only"})) == []
        assert _ok(client.get(f"{other}/records")) == [foreign]
        edit = _operation(REQUIREMENT, expected_revision=1)
        for p, record_id in [(base, fid), (other, rid), (base, missing_record["record_id"])]:
            assert client.get(f"{p}/records/{record_id}").status_code == 404
            assert client.post(f"{p}/records/{record_id}/revisions", json=edit).status_code == 404
        assert client.get(f"{missing}/records").status_code == 404
        assert client.get(f"{missing}/history").status_code == 404
        assert client.get(f"{missing}/records/{rid}").status_code == 404
        assert client.post(f"{missing}/records", json=_operation(REQUIREMENT)).status_code == 404
        assert client.post(f"{missing}/records/{rid}/revisions", json=edit).status_code == 404
        assert client.post(f"{missing}/links", json=_edge(dec, "addresses", req)).status_code == 404
        assert [_ok(client.get(f"{p}/history")) for p in (base, other)] == histories
        assert len(_ok(client.get(f"{base}/records"))) == 3
        for p, record in [(base, req), (base, dec), (base, ev), (other, foreign)]:
            assert _ok(client.get(f"{p}/records/{record['record_id']}")) == {
                "record": record,
                "links": [],
            }
        assert len(_ok(client.get("/workspaces"))) == 2


def test_edits_check_revision_kind_and_operation_identity(tmp_path: Path) -> None:
    with _client(tmp_path / "edits.db") as client:
        base = _workspace(client)
        create = _operation(REQUIREMENT)
        old = _ok(client.post(f"{base}/records", json=create))
        other = _create(client, base, REQUIREMENT)
        url = f"{base}/records/{old['record_id']}"
        edit = _operation({**REQUIREMENT, "acceptance": "95% efficiency"}, expected_revision=1)
        current = _ok(client.post(f"{url}/revisions", json=edit))
        assert current["record_id"] == old["record_id"] and current["revision"] == 2
        assert current["created_at"] == old["created_at"]
        assert current["content"] == {"description": "", **edit["content"]}
        for request, status in [
            (_operation(REQUIREMENT, expected_revision=1), 409),  # another editor used v1
            (_operation(DECISION, expected_revision=2), 422),  # valid content, wrong kind
            ({**edit, "expected_revision": 2}, 409),  # same key but new precondition
            ({**edit, "content": REQUIREMENT}, 409),
        ]:
            assert client.post(f"{url}/revisions", json=request).status_code == status
        assert (
            client.post(f"{base}/records", json={**create, "content": DECISION}).status_code == 409
        )
        other_url = f"{base}/records/{other['record_id']}"
        assert client.post(f"{other_url}/revisions", json=edit).status_code == 409
        assert _ok(client.get(other_url))["record"] == other
        assert _ok(client.get(url))["record"] == current
        assert _ok(client.get(f"{base}/records", params={"q": "90%"})) == [other]
        assert _ok(client.get(f"{base}/records", params={"q": "95%"})) == [current]
        events = _ok(client.get(f"{base}/history"))
        assert [(e["action"], e["record"]) for e in events] == [
            ("revised", current),
            ("created", other),
            ("created", old),
        ]


def _write_before_restart(db: Path) -> list[tuple[str, dict, dict]]:
    """Run in the first interpreter; save exactly what the caller sent and received."""
    writes: list[tuple[str, dict, dict]] = []
    with _client(db) as client:

        def post(path: str, request: dict) -> dict:
            response = _ok(client.post(path, json=request))
            writes.append((path, request, response))
            return response

        wid = str(uuid4())
        workspace = post("/workspaces", {"workspace_id": wid, "name": "Restart"})
        assert workspace["workspace_id"] == wid
        base = f"/workspaces/{wid}/project"
        records = f"{base}/records"
        req = post(records, _operation(REQUIREMENT))
        ev = post(records, _operation(EVIDENCE))
        revisions = f"{records}/{req['record_id']}/revisions"
        post(revisions, _operation({**REQUIREMENT, "title": "Second"}, expected_revision=1))
        post(f"{base}/links", _edge(ev, "supports", req))
        post(revisions, _operation({**REQUIREMENT, "title": "Third"}, expected_revision=2))
    return writes


def test_mutation_replays_after_process_restart_return_original_results(tmp_path: Path) -> None:
    db = tmp_path / "restart.db"
    with ProcessPoolExecutor(
        max_workers=1, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        writes = pool.submit(_write_before_restart, db).result(timeout=60)

    workspace, first, evidence, second, link, third = [response for _, _, response in writes]
    assert [r["revision"] for r in (first, second, third)] == [1, 2, 3]
    base = f"/workspaces/{workspace['workspace_id']}/project"
    with _client(db) as client:
        before = _ok(client.get(f"{base}/history"))
        assert [(e["action"], e["record"], e["link"]) for e in before] == [
            ("revised", third, None),
            ("linked", None, link),
            ("revised", second, None),
            ("created", evidence, None),
            ("created", first, None),
        ]
        for path, request, original in writes:
            assert _ok(client.post(path, json=request)) == original
        assert _ok(client.get("/workspaces")) == [workspace]
        heads = _ok(client.get(f"{base}/records"))
        assert len(heads) == 2 and evidence in heads and third in heads
        assert _ok(client.get(f"{base}/records/{first['record_id']}")) == {
            "record": third,
            "links": [link],
        }
        assert _ok(client.get(f"{base}/history")) == before
