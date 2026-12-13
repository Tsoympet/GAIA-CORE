import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from gaia.cli import app
from gaia.core.runtime import create_runtime
from gaia.server.app import create_app
from gaia.skills.manifest import MAX_TEXT_BYTES, TRUSTED_KEYS, SkillError

PACKAGE = Path(__file__).resolve().parents[2] / "examples/skills/citation-count-1.0.0.json"
REF = "citation-count@1.0.0"
NAME = f"skill:{REF}"


def test_cli_lifecycle(tmp_path: Path) -> None:
    db = tmp_path / "registry.sqlite"
    cli = CliRunner()
    scope = ["skills", "--db", str(db)]
    allowed = [*scope, "--allow", REF]
    assert cli.invoke(app, [*scope, "verify", str(PACKAGE)]).exit_code == 0
    assert not db.exists()
    assert cli.invoke(app, [*scope, "install", str(PACKAGE)]).exit_code == 1
    installed = cli.invoke(app, [*allowed, "install", str(PACKAGE)])
    assert installed.exit_code == 0
    assert cli.invoke(app, [*allowed, "install", str(PACKAGE)]).output == installed.output
    assert cli.invoke(app, [*scope, "inspect", REF]).output == installed.output
    bad = [*scope, "--allow", "citation-count@2.0.0", "invoke", REF, "one"]
    assert cli.invoke(app, bad, input="[4]").exit_code == 1
    invocation = [*allowed, "invoke", REF, "one"]
    result = cli.invoke(app, invocation, input="[2] [2]")
    assert result.exit_code == 0 and json.loads(result.output)["citation_count"] == 2
    assert cli.invoke(app, invocation, input="[2] [2]").output == result.output
    assert cli.invoke(app, invocation, input="[1]").exit_code == 1
    assert cli.invoke(app, [*scope, "revoke", REF]).exit_code == 1
    revoked = cli.invoke(app, [*allowed, "revoke", REF])
    assert revoked.exit_code == 0
    assert cli.invoke(app, [*allowed, "revoke", REF]).output == revoked.output
    assert cli.invoke(app, invocation, input="[2] [2]").exit_code == 1
    assert cli.invoke(app, [*allowed, "install", str(PACKAGE)]).exit_code == 1
    assert cli.invoke(app, [*scope, "receipt", "one"]).output == result.output


def test_trust_is_operator_configuration(tmp_path: Path) -> None:
    path = tmp_path / "trusted.json"
    cli = CliRunner()
    args = ["skills", "--trust-file", str(path), "verify", str(PACKAGE)]
    path.write_text(json.dumps({signer: key.hex() for signer, key in TRUSTED_KEYS.items()}))
    assert cli.invoke(app, args).exit_code == 0
    for bad in ("{}", "[]", '{"odd":"secret"}', '{"bad":1, "bad":1}', "x" * 4097):
        path.write_text(bad)
        refused = cli.invoke(app, args)
        assert refused.exit_code == 1
        assert "secret" not in refused.output
    with pytest.raises(SkillError):
        create_runtime(skills_db=tmp_path / "db", allowed_skills=["*"])
    with pytest.raises(ValueError, match="requires skills_db"):
        create_runtime(allowed_skills=[REF])


def test_api_is_opt_in_rechecks_policy_and_observes_cli_revocation(tmp_path: Path) -> None:
    db = tmp_path / "skills.sqlite"
    cli = CliRunner()
    management = ["skills", "--db", str(db), "--allow", REF]
    assert cli.invoke(app, [*management, "install", str(PACKAGE)]).exit_code == 0
    assert TestClient(create_app()).get(f"/skills/{REF}").status_code == 503
    text = {"content-type": "text/plain"}
    url = f"/skills/{REF}/invoke/doc1"
    # Opening an installed registry never restores invocation grants.
    with TestClient(create_app(create_runtime(skills_db=db))) as blocked:
        assert blocked.post(url, headers=text, content="[2]").status_code == 403
        tools = blocked.get("/tools/status").json()["data"]["tools"]
        assert not next(item for item in tools if item["name"] == NAME)["available"]
    runtime = create_runtime(skills_db=db, allowed_skills=[REF])
    with TestClient(create_app(runtime)) as client:
        assert client.get(f"/skills/{REF}").json()["manifest"]["operation"] == "citation.count"
        before = runtime.permission_manager.audit_log.recent()
        catalog = client.get("/tools/status").json()["data"]
        assert catalog["execution"] == "status_only"
        statuses = {item["name"]: item for item in catalog["tools"]}
        assert statuses[NAME]["permission"] == "skill.invoke" and statuses[NAME]["available"]
        assert not statuses["network"]["available"]
        assert runtime.permission_manager.audit_log.recent() == before
        assert client.get("/skills/receipts/doc1").status_code == 404
        assert client.post(url, json={"file": "notes"}).status_code == 415
        assert client.post(url, content=b"\xff", headers=text).status_code == 422
        assert client.post(url, content="x" * 1025, headers=text).status_code == 422
        assert client.post(url, content="x" * (MAX_TEXT_BYTES + 1), headers=text).status_code == 413
        got = client.post(url, content="[2] [1]", headers=text)
        assert got.status_code == 200 and got.json()["citation_count"] == 2
        assert client.post(url, content="[1]", headers=text).status_code == 409
        assert client.post("/security/kill-switch", params={"reason": "pause"}).status_code == 200
        assert client.post(url, content="[2] [1]", headers=text).status_code == 403
        assert client.delete("/security/kill-switch").status_code == 200
        assert client.post(url, content="[2] [1]", headers=text).json() == got.json()
        assert cli.invoke(app, [*management, "revoke", REF]).exit_code == 0
        assert client.post(url, content="[2] [1]", headers=text).status_code == 409
        assert client.get("/skills/receipts/doc1").json() == got.json()
        catalog = client.get("/tools/status").json()["data"]
        assert NAME not in {item["name"] for item in catalog["tools"]}
    with TestClient(create_app(create_runtime(skills_db=db, allowed_skills=[REF]))) as restarted:
        assert restarted.get(f"/skills/{REF}").json()["revoked_at"]
        assert restarted.post(url, content="[2] [1]", headers=text).status_code == 409
        assert restarted.get("/skills/receipts/doc1").json() == got.json()
