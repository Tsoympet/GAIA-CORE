"""Exercise the pin boundary through HTTP, with independent project and research stores."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from gaia.server import create_app
from gaia.workspaces import SQLiteWorkspaceStore

FIXTURES = Path(__file__).resolve().parents[2] / "examples" / "research-campaign"
CAMPAIGNS = "/research/ana/catalog/campaigns"
EVIDENCE = {"kind": "evidence", "title": "Field notes", "source": "Legacy notebook reference"}
REQUIREMENT = {"kind": "requirement", "title": "Catalog coverage", "acceptance": "Readable notes"}
DECISION = {"kind": "decision", "title": "Keep originals", "rationale": "Retain the notebook"}


def _client(folder: Path, research: str = "research.db") -> TestClient:
    app = create_app(research_db=folder / research)
    app.state.services.workspaces = SQLiteWorkspaceStore(folder / "project.db")
    return TestClient(app)


def _workspace(api: TestClient) -> str:
    workspace = api.post("/workspaces", json={"name": "Field station"}).raise_for_status().json()
    return f"/workspaces/{workspace['workspace_id']}/project"


def _record(api: TestClient, project: str, content: dict = EVIDENCE) -> str:
    records = f"{project}/records"
    record = api.post(records, json={"operation_id": str(uuid4()), "content": content})
    return f"{records}/{record.raise_for_status().json()['record_id']}"


def _revise_evidence(api: TestClient, record: str) -> None:
    edit = {
        "operation_id": str(uuid4()),
        "expected_revision": 1,
        "content": {**EVIDENCE, "title": "Rechecked notes"},
    }
    assert api.post(f"{record}/revisions", json=edit).raise_for_status().json()["revision"] == 2


def _attach(api: TestClient, campaign: str, source: str) -> None:
    text = (FIXTURES / f"{source}.txt").read_bytes().decode("utf-8")
    api.put(f"{CAMPAIGNS}/{campaign}/sources/{source}", json={"text": text}).raise_for_status()


def _review(api: TestClient, url: str, decision: str = "accepted") -> None:
    body = {"reviewer": "bea", "decision": decision, "note": "Checked the catalog cards."}
    api.put(f"{url}/review", json=body).raise_for_status()


def _report(
    api: TestClient, campaign: str = "trial", *, source: str = "card-a", accepted: bool = True
) -> dict:
    plan = json.loads((FIXTURES / "plan.json").read_bytes())
    api.put(f"{CAMPAIGNS}/{campaign}", json=plan).raise_for_status()
    _attach(api, campaign, source)
    url = f"{CAMPAIGNS}/{campaign}/reports/1"
    receipt = api.put(url).raise_for_status().json()
    if accepted:
        _review(api, url)
    return {
        "owner": "ana",
        "project": "catalog",
        "campaign": campaign,
        "revision": 1,
        "snapshot_sha256": receipt["snapshot_sha256"],
        "evidence_revision": 1,
    }


def _dump(path: Path) -> str:
    with closing(sqlite3.connect(path)) as db:
        return "\n".join(db.iterdump())


def _post_pin(api: TestClient, record: str, body: dict) -> dict:
    pin = api.post(f"{record}/report-pins", json=body).raise_for_status().json()
    assert pin["pin_id"]
    datetime.fromisoformat(pin["created_at"])
    assert pin == {
        **body,
        "pin_id": pin["pin_id"],
        "workspace_id": record.split("/")[2],
        "record_id": record.rsplit("/", 1)[1],
        "created_at": pin["created_at"],
    }
    return pin


def test_pins_survive_revisions_retries_and_reopen_without_changing_graph(tmp_path: Path) -> None:
    with _client(tmp_path) as api:
        first = _report(api)
        second = {**_report(api, "replica", source="card-b"), "evidence_revision": 2}
        plan = json.loads((FIXTURES / "plan.json").read_bytes())
        unrelated = "Notes from an unrelated investigation"
        api.put(f"{CAMPAIGNS}/unrelated", json={**plan, "question": unrelated}).raise_for_status()
        research_before = _dump(tmp_path / "research.db")
        project = _workspace(api)
        record, target = _record(api, project), _record(api, project, REQUIREMENT)
        pins = f"{record}/report-pins"
        link = {
            "source_id": record.rsplit("/", 1)[1],
            "relation": "supports",
            "target_id": target.rsplit("/", 1)[1],
        }
        api.post(f"{project}/links", json=link).raise_for_status()
        surfaces = (record, target, f"{project}/records", f"{project}/history")
        graph = [api.get(url).raise_for_status().json() for url in surfaces]
        assert graph[0]["record"]["content"]["source"] == EVIDENCE["source"]
        assert graph[0]["links"] == graph[1]["links"] and len(graph[0]["links"]) == 1
        assert api.get(pins).raise_for_status().json() == []
        prior_rows = set(_dump(tmp_path / "project.db").splitlines())
        one = _post_pin(api, record, first)
        assert _post_pin(api, record, first) == one
        assert [api.get(url).raise_for_status().json() for url in surfaces] == graph
        additions = "\n".join(set(_dump(tmp_path / "project.db").splitlines()) - prior_rows)
        for marker in (EVIDENCE["source"], REQUIREMENT["acceptance"], "Field station"):
            assert marker not in additions

        _revise_evidence(api, record)
        revised_graph = [api.get(url).raise_for_status().json() for url in surfaces]
        assert _post_pin(api, record, first) == one  # A retry against the old evidence revision.
        two = _post_pin(api, record, second)
        assert one["pin_id"] != two["pin_id"]

    with _client(tmp_path) as reopened:
        listed = reopened.get(pins).raise_for_status().json()
        assert len(listed) == 2 and one in listed and two in listed
        for pin in listed:
            expected = reopened.get(f"{CAMPAIGNS}/{pin['campaign']}/reports/1/text")
            text = reopened.get(f"{pins}/{pin['pin_id']}/text").raise_for_status()
            assert text.headers["content-type"].split(";")[0] == "text/plain"
            assert text.content == expected.raise_for_status().content
            assert pin["snapshot_sha256"] in text.text
        assert _post_pin(reopened, record, first) == one
        assert _post_pin(reopened, record, second) == two
        assert len(reopened.get(pins).raise_for_status().json()) == 2
        assert [reopened.get(url).raise_for_status().json() for url in surfaces] == revised_graph

    assert _dump(tmp_path / "research.db") == research_before
    project_data = _dump(tmp_path / "project.db")
    # Check persisted rows, not just the public pin projection. Source headers are not findings.
    for spec in plan["sources"]:
        header = (FIXTURES / f"{spec['id']}.txt").read_text().splitlines()[0]
        for marker in (header, spec["origin"], spec["sha256"]):
            assert marker not in project_data
            assert marker.encode().hex() not in project_data.lower()
    for marker in (
        unrelated,
        plan["question"],
        "shelf: cedar",
        "shelf: elm",
        "Checked the catalog cards.",
    ):
        assert marker not in project_data


def test_review_digest_revision_and_validation_failures_do_not_create_pins(tmp_path: Path) -> None:
    with _client(tmp_path) as api:
        record = _record(api, _workspace(api))
        pins = f"{record}/report-pins"
        first = _report(api, accepted=False)
        reports = f"{CAMPAIGNS}/trial/reports"
        assert api.post(pins, json=first).status_code == 409
        _review(api, f"{reports}/1", "changes_requested")
        assert api.post(pins, json=first).status_code == 409

        _attach(api, "trial", "card-b")
        receipt = api.put(f"{reports}/2").raise_for_status().json()
        _review(api, f"{reports}/2")
        second = {**first, "revision": 2, "snapshot_sha256": receipt["snapshot_sha256"]}
        assert api.post(pins, json=first).status_code == 409  # Only revision 2 is accepted.
        assert api.post(pins, json={**second, "snapshot_sha256": "0" * 64}).status_code == 409
        for invalid in (
            {k: v for k, v in second.items() if k != "snapshot_sha256"},
            {**second, "snapshot_sha256": "not-a-digest"},
            {**second, "owner": "../ana"},
            {**second, "revision": 0},
            {**second, "evidence_revision": 0},
            {**second, "text": "never copy this supplied text"},
        ):
            assert api.post(pins, json=invalid).status_code == 422, invalid
        _revise_evidence(api, record)
        assert api.post(pins, json=second).status_code == 409  # Not an existing retry.
        assert api.get(pins).raise_for_status().json() == []
        current = {**second, "evidence_revision": 2}
        pin = _post_pin(api, record, current)
        assert api.post(pins, json={**current, "snapshot_sha256": "0" * 64}).status_code == 409
        assert api.get(pins).raise_for_status().json() == [pin]
        text = api.get(f"{pins}/{pin['pin_id']}/text").raise_for_status()
        assert text.content == api.get(f"{reports}/2/text").raise_for_status().content


def test_record_kind_and_scoped_lookups(tmp_path: Path) -> None:
    with _client(tmp_path) as api:
        body = _report(api)
        project, other = _workspace(api), _workspace(api)
        record, sibling, foreign = _record(api, project), _record(api, project), _record(api, other)
        pins = f"{record}/report-pins"
        for content in (REQUIREMENT, DECISION):
            wrong_kind = _record(api, project, content)
            assert api.post(f"{wrong_kind}/report-pins", json=body).status_code == 422
        for missing in (
            {"owner": "elsewhere"},
            {"project": "other"},
            {"campaign": "absent"},
            {"revision": 2},
        ):
            assert api.post(pins, json={**body, **missing}).status_code == 404, missing
        assert api.get(pins).raise_for_status().json() == []
        pin = _post_pin(api, record, body)
        suffix = f"/report-pins/{pin['pin_id']}/text"
        for path in (
            record.replace(project, other),
            record.replace(project, f"/workspaces/{uuid4()}/project"),
            f"{project}/records/{uuid4()}",
        ):
            assert api.get(f"{path}/report-pins").status_code == 404
            assert api.post(f"{path}/report-pins", json=body).status_code == 404
            assert api.get(path + suffix).status_code == 404
        for path in (sibling, foreign):
            assert api.get(f"{path}/report-pins").raise_for_status().json() == []
            assert api.get(path + suffix).status_code == 404
        assert api.get(f"{pins}/{uuid4()}/text").status_code == 404
        assert api.get(pins).raise_for_status().json() == [pin]


def test_source_corruption_prevents_resolution_and_new_pins(tmp_path: Path) -> None:
    with _client(tmp_path) as api:
        body = _report(api)
        project = _workspace(api)
        record, other = _record(api, project), _record(api, project)
        pin = _post_pin(api, record, body)
        text = f"{record}/report-pins/{pin['pin_id']}/text"
        assert "[card-a:L3] shelf: cedar" in api.get(text).raise_for_status().text
        # Findings and citations still match, but the exact source bytes no longer do.
        with sqlite3.connect(tmp_path / "research.db") as db:
            changed = db.execute(
                "UPDATE research_sources SET body=body || ? WHERE source='card-a'",
                ("\nChanged after acceptance",),
            )
            assert changed.rowcount == 1
        for response in (api.get(text), api.post(f"{other}/report-pins", json=body)):
            assert response.status_code == 500
            assert "shelf: cedar" not in response.text
            assert "Changed after acceptance" not in response.text
        assert api.get(f"{other}/report-pins").raise_for_status().json() == []


def test_text_checks_acceptance_and_pinned_digest_on_research_remount(tmp_path: Path) -> None:
    with _client(tmp_path) as api:
        body = _report(api)
        record = _record(api, _workspace(api))
        pin = _post_pin(api, record, body)
    text = f"{record}/report-pins/{pin['pin_id']}/text"
    # Same project DB, different research mount. Valid coordinates alone must not serve text.
    with _client(tmp_path, "unaccepted.db") as reopened:
        assert reopened.get(text).status_code == 404
        assert _report(reopened, accepted=False) == body  # Identical snapshot, missing review.
        assert reopened.get(text).status_code == 409
        _review(reopened, f"{CAMPAIGNS}/trial/reports/1", "changes_requested")
        assert reopened.get(text).status_code == 409
    with _client(tmp_path, "replacement.db") as reopened:
        replacement = _report(reopened, source="card-b")
        assert replacement["snapshot_sha256"] != body["snapshot_sha256"]
        assert reopened.get(text).status_code == 409
