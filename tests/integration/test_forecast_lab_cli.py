"""Use the operator surface; no server, scheduler, model provider or physical device."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from gaia.cli import app
from gaia.evidence.ledger import EvidenceLedger


def test_frozen_operator_workflow_and_restart(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    scope = ["forecast-lab", "--db", str(db), "--owner", "ana", "--project", "thermal"]
    runner = CliRunner()

    def cli(*args: str) -> dict[str, Any]:
        cmd = runner.invoke(app, [*scope, *args])
        assert cmd.exit_code == 0, (cmd.output, cmd.exception)
        return json.loads(cmd.output)

    def refused(*args: str, reason: str) -> None:
        cmd = runner.invoke(app, [*scope, *args])
        assert cmd.exit_code != 0 and reason in cmd.output, (cmd.output, cmd.exception)

    fixture = cli("scenario")
    refused("freeze", "trial", "--command", "anything", reason="No such option")
    refused("freeze", "trial", "--divisor", "0", reason="greater than or equal to 2")
    refused("freeze", "trial", "--budget", "25", reason="less than or equal to 24")
    refused("run", "trial", reason="no manifest")
    cli("freeze", "tiny", "--budget", "23")
    refused("run", "tiny", reason="budget is insufficient")
    assert set(cli("show", "tiny")) == {"manifest"}
    plan = cli("freeze", "trial")
    assert plan["body"]["dataset_sha256"] == fixture["sha256"]
    refused("freeze", "trial", "--divisor", "3", reason="different frozen plan")
    refused("replay", "trial", "1", reason="no result")

    run = cli("run", "trial")
    sha = run["sha256"]
    # Golden identity covers the fixture, scope, generation, full predictions and metric rule.
    assert sha == "09ef0c32efed57f2981718585b7e2b7c697c6bc23035c1fe516b16710586b004"
    assert run == cli("run", "trial") and run["body"]["manifest_sha256"] == plan["sha256"]
    assert run["body"]["classification"] == "untrusted_simulation"
    decision = ["review", "trial", sha, "bea", "accepted", "Checked fixture and replay."]
    refused(*decision, reason="requires a matching replay")
    refused("replay", "trial", "2", reason="consecutive replay")
    for n in ("1", "2"):
        replay = cli("replay", "trial", n)
        assert replay == cli("replay", "trial", n)
        assert replay["body"]["observed_sha256"] == replay["body"]["expected_sha256"] == sha
        assert replay["body"]["predictions_used"] == 24
    refused("replay", "trial", "3", reason="replay budget")
    refused("review", "trial", sha, "ana", "accepted", "Yes.", reason="distinct")
    refused("review", "trial", "0" * 64, "bea", "accepted", "Yes.", reason="digest")
    approved = cli(*decision)
    assert cli("active") == approved["body"]["active_after"]
    assert cli("freeze", "trial") == plan  # Late retry doesn't re-freeze against new baseline.

    # A fresh Python process actually *uses* the promoted config to score another baseline.
    cli("freeze", "next", "--divisor", "6")
    entrypoint = [sys.executable, "-m", "gaia", *scope]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    restarted = subprocess.run(
        [*entrypoint, "run", "next"],
        env=env,
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        check=True,
        text=True,
        timeout=30,
    )
    assert json.loads(restarted.stdout)["body"]["baseline"] == run["body"]["candidate"]
    undo = ["rollback", "trial", "bea", "Restore the prior simulation config."]
    rolled_back = cli(*undo)
    assert cli("active") == {
        "model": {"kind": "persistence"},
        "generation": 2,
        "accepted_from": None,
    }
    assert cli(*decision) == approved and cli(*undo) == rolled_back
    assert cli("active")["generation"] == 2  # Neither old request reactivates the candidate.
    refused("rollback", "trial", "bea", "New reason.", reason="different rollback")
    cli("freeze", "restored")
    assert cli("run", "restored")["body"]["baseline"] == run["body"]["baseline"]
    history = cli("show", "trial")
    assert list(history) == ["manifest", "result", "replay-1", "replay-2", "accepted", "rollback"]
    ledger = EvidenceLedger(db)
    assert ledger.verify_chain()
    result_record = ledger.get(run["evidence_id"])
    rollback_record = ledger.get(rolled_back["evidence_id"])
    assert result_record and result_record.parent_evidence_id == plan["evidence_id"]
    assert rollback_record and rollback_record.parent_evidence_id == approved["evidence_id"]
    for option in ("--owner", "--project"):
        other = scope.copy()
        other[other.index(option) + 1] = "elsewhere"
        assert runner.invoke(app, [*other, "show", "trial"]).exit_code == 1
        assert json.loads(runner.invoke(app, [*other, "active"]).output)["generation"] == 0
