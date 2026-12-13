"""Drive the checked-in catalog inquiry via CLI and HTTP across fresh app/store instances."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from gaia.cli import app
from gaia.server.app import create_app

FIXTURES = Path(__file__).resolve().parents[2] / "examples" / "research-campaign"
BASE = "/research/ana/catalog/campaigns"
TRIAL = f"{BASE}/trial"


def test_offline_fixture_with_interrupted_collection_and_review(tmp_path: Path) -> None:
    db = tmp_path / "scoped.sqlite"
    runner = CliRunner()
    scope = ["research", "--owner", "ana", "--project", "catalog", "--db", str(db)]

    def cli(*args: str, ok: bool = True) -> str:
        result = runner.invoke(app, [*scope, *args])
        assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
        return result.output

    creation = cli("create", "trial", str(FIXTURES / "plan.json"))
    assert json.loads(cli("list")) == ["trial"]
    cli("attach", "trial", "card-a", str(FIXTURES / "card-b.txt"), ok=False)
    cli("attach", "trial", "card-a", str(FIXTURES / "card-a.txt"))
    reason = {"reviewer": "bea", "decision": "changes_requested", "note": "Attach card B."}
    r1 = f"{TRIAL}/reports/1"
    r2 = f"{TRIAL}/reports/2"
    with TestClient(create_app(research_db=db)) as first:
        receipt = first.put(r1).raise_for_status().json()
        assert json.loads(cli("submit", "trial", "1")) == receipt
        initial = first.get(r1).raise_for_status().json()
        assert initial["review"] is None
        assert all(f["result"] == "incomplete" for f in initial["snapshot"]["findings"])
        cli("attach", "trial", "card-b", str(FIXTURES / "card-b.txt"), ok=False)
        review = first.put(f"{r1}/review", json=reason).raise_for_status().json()
        assert first.put(r2).status_code == 409  # No new evidence.
    with TestClient(create_app(research_db=db)) as second:
        assert second.get(TRIAL).json()["state"] == "changes_requested"
        assert second.put(f"{r1}/review", json=reason).json() == review
        body = {"text": (FIXTURES / "card-b.txt").read_bytes().decode()}
        second.put(f"{TRIAL}/sources/card-b", json=body).raise_for_status()
        second.put(r2).raise_for_status()
        # Late retries of old requests neither create revisions nor change the current state.
        assert second.put(r1).json() == receipt
        assert second.put(f"{r1}/review", json=reason).json() == review
        assert second.get(TRIAL).json()["state"] == "pending_review"
        assert second.get(r1).json() == {**initial, "review": review}

    cli("review", "trial", "2", "bea", "accepted", "Gaps and conflict are reported.")
    assert cli("create", "trial", str(FIXTURES / "plan.json")) == creation
    cli("attach", "trial", "card-b", str(FIXTURES / "card-b.txt"))
    cli("review", "trial", "2", "bea", "changes_requested", "Changed mind.", ok=False)
    assert json.loads(cli("show", "trial"))["state"] == "accepted"
    package = tmp_path / "report.json"
    package.write_text(cli("export", "trial", "2", "--format", "json"))
    data = json.loads(package.read_bytes())
    assert data["snapshot"]["findings"] == [
        {
            "field": "item",
            "predicted": "postcard",
            "result": "matches_prediction",
            "citations": [
                {"source": source, "line": 2, "quote": "item: postcard", "value": "postcard"}
                for source in ("card-a", "card-b")
            ],
            "missing_sources": [],
            "missing_field": [],
        },
        {
            "field": "shelf",
            "predicted": "cedar",
            "result": "conflicting",
            "citations": [
                {"source": "card-a", "line": 3, "quote": "shelf: cedar", "value": "cedar"},
                {"source": "card-b", "line": 3, "quote": "shelf: elm", "value": "elm"},
            ],
            "missing_sources": [],
            "missing_field": [],
        },
        {
            "field": "finish",
            "predicted": "matte",
            "result": "incomplete",
            "citations": [
                {"source": "card-a", "line": 4, "quote": "finish: matte", "value": "matte"}
            ],
            "missing_sources": [],
            "missing_field": ["card-b"],
        },
    ]
    assert data["review"]["decision"] == "accepted"
    for source in ("card-a", "card-b"):
        assert (
            data["evidence"][source]["text"].encode() == (FIXTURES / f"{source}.txt").read_bytes()
        )
    text_report = cli("export", "trial", "2")
    assert "[card-a:L3] shelf: cedar" in text_report and "[card-b:L3] shelf: elm" in text_report
    assert "No nonempty matching field in: card-b" in text_report
    with TestClient(create_app(research_db=db)) as third:
        assert third.get(r2).json() == data
        assert third.get(f"{r2}/text").text == text_report
    db.rename(tmp_path / "unmounted.sqlite")
    assert json.loads(cli("verify", str(package)))["snapshot_sha256"] == data["snapshot_sha256"]
    data["evidence"]["card-b"]["text"] += "finish: matte"
    package.write_text(json.dumps(data))
    assert "digest mismatch" in cli("verify", str(package), ok=False)
    assert not db.exists()  # Verification used the export alone.


def test_scopes_and_untrusted_inputs(tmp_path: Path) -> None:
    plan = json.loads((FIXTURES / "plan.json").read_bytes())
    text = {"text": (FIXTURES / "card-a.txt").read_text()}
    with TestClient(create_app(research_db=tmp_path / "db")) as api:
        api.put(TRIAL, json=plan).raise_for_status()
        for root in (BASE.replace("ana", "bea"), BASE.replace("catalog", "elsewhere")):
            trial = f"{root}/trial"
            assert api.get(root).json() == []
            assert api.get(trial).status_code == 404
            assert api.put(f"{trial}/sources/card-a", json=text).status_code == 404
            assert api.put(f"{trial}/reports/1").status_code == 404
            assert api.get(f"{trial}/reports/1/text").status_code == 404
            assert (
                api.put(
                    f"{trial}/reports/1/review",
                    json={"reviewer": "lin", "decision": "accepted", "note": "Checked."},
                ).status_code
                == 404
            )
            api.put(trial, json={**plan, "question": "A different question?"}).raise_for_status()
            api.put(f"{trial}/reports/1").raise_for_status()
        assert api.get(TRIAL).json()["baseline"] == plan
        source = f"{TRIAL}/sources/card-a"
        invalid = api.put(
            source, content=b'{"text":"\\ud800"}', headers={"Content-Type": "application/json"}
        )
        assert invalid.status_code == 422 and "input" not in invalid.json()["detail"][0]
        assert api.put(source, json={"path": "/etc/hosts"}).status_code == 422
        assert api.put(source, json={**text, "origin": "changed"}).status_code == 422
        assert api.put(source, json={"text": "unsupported assertion"}).status_code == 409
        assert api.put(f"{TRIAL}/sources/other", json=text).status_code == 404
        assert api.put(f"{TRIAL}/reports/0").status_code == 422
        assert api.put(f"{TRIAL}/reports/1", json={"findings": ["fake"]}).status_code == 422
        assert api.get(f"{TRIAL}/reports/1").status_code == 404
        assert api.get(TRIAL).json()["attached"] == []
        api.put(source, json=text).raise_for_status()
        assert api.get(BASE.replace("ana", "bea") + "/trial/reports/1").json()["evidence"] == {}
