"""Reproduce the v1 protocol from exact source bytes; exercise transactional negative paths."""

import json
import socket
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError

from gaia.research.models import (
    CampaignKey,
    Hypothesis,
    Plan,
    Report,
    Review,
    SourceSpec,
    SourceText,
)
from gaia.research.protocol import Conflict, IntegrityError, NotFound, digest, reproduce, verify
from gaia.research.store import CampaignStore

KEY = CampaignKey(owner="ana", project="catalog", campaign="trial")
REVIEW = Review(reviewer="bea", decision="accepted", note="Checked the literal quotes.")


def baseline(*texts: str) -> Plan:
    return Plan(
        question="What do the offline notes say about paper color?",
        hypotheses=[Hypothesis(field="color", predicted="blue")],
        sources=[
            SourceSpec(
                id=f"s{i}", origin=f"urn:sample:note:{i}", sha256=sha256(t.encode()).hexdigest()
            )
            for i, t in enumerate(texts)
        ],
    )


@pytest.mark.parametrize(
    ("texts", "count", "state", "lines", "missing", "no_field"),
    [
        (["color: blue"], 0, "incomplete", [], ["s0"], []),
        (["color: blue", "color: red"], 1, "incomplete", [1], ["s1"], []),
        (["color: blue", "color: \t"], 2, "incomplete", [1], [], ["s1"]),
        (["color: blue\ncolor: red", "other: ignored"], 1, "conflicting", [1, 2], ["s1"], []),
        (["color: blue", "color: Blue"], 2, "conflicting", [1, 1], [], []),
        (["other: blue\ncolor: red"], 1, "differs_from_prediction", [2], [], []),
        (
            ["other: Β\ncolor:  blue \t", "line\r\ncolor:\tblue\r\n"],
            2,
            "matches_prediction",
            [2, 2],
            [],
            [],
        ),
    ],
)
def test_literal_findings_and_exact_lines(
    texts: list[str],
    count: int,
    state: str,
    lines: list[int],
    missing: list[str],
    no_field: list[str],
) -> None:
    plan = baseline(*texts)
    evidence = {f"s{i}": SourceText(text=t) for i, t in enumerate(texts[:count])}
    snap = reproduce(KEY, 1, plan, evidence)
    f = snap.findings[0]
    assert (f.result, f.missing_sources, f.missing_field) == (state, missing, no_field)
    assert [c.line for c in f.citations] == lines
    for c in f.citations:
        assert c.quote == evidence[c.source].text.splitlines()[c.line - 1]
        assert c.value == c.quote.split(":", 1)[1].strip()


@pytest.mark.parametrize(
    "text", ["", "  ", "\x1b[2J", "a\rb", "x\n" * 257, "é" * 1025, ("é" * 256 + "\n") * 32]
)
def test_source_format_and_budgets(text: str) -> None:
    with pytest.raises(ValidationError):
        SourceText(text=text)


def test_rejection_does_not_consume_identity_or_revision(tmp_path: Path) -> None:
    db = CampaignStore(tmp_path / "campaigns.db")
    text = "color: blue\r\n"
    plan = baseline(text)
    with pytest.raises(ValidationError, match="duplicate source content"):
        baseline(text, text)
    db.create(KEY, plan)
    with pytest.raises(Conflict, match="different frozen baseline"):
        db.create(KEY, baseline("color: red"))
    with pytest.raises(Conflict, match="source bytes"):
        db.attach(KEY, "s0", SourceText(text=text.replace("\r\n", "\n")))
    with pytest.raises(NotFound):
        db.attach(KEY, "s1", SourceText(text=text))
    with pytest.raises(NotFound):
        db.review(KEY, 1, REVIEW)
    with pytest.raises(Conflict):
        db.submit(KEY, 2)
    assert db.show(KEY)["history"] == db.show(KEY)["attached"] == []
    db.attach(KEY, "s0", SourceText(text=text))
    db.submit(KEY, 1)
    with pytest.raises(Conflict, match="distinct"):
        db.review(KEY, 1, Review(reviewer=KEY.owner, decision="accepted", note="Self review"))
    assert db.show(KEY)["state"] == "pending_review"
    db.review(KEY, 1, REVIEW)
    assert db.report(KEY, 1).evidence["s0"].text.encode() == text.encode()
    with pytest.raises(Conflict):
        db.submit(KEY, 2)


@pytest.mark.parametrize("tamper", ["quote", "line", "source", "omission", "result", "bytes"])
def test_export_verifier_does_not_trust_supplied_findings(tmp_path: Path, tamper: str) -> None:
    db = CampaignStore(tmp_path / "test.sqlite")
    texts = ["header\ncolor: blue", "color: red"]
    db.create(KEY, baseline(*texts))
    for i, text in enumerate(texts):
        db.attach(KEY, f"s{i}", SourceText(text=text))
    db.submit(KEY, 1)
    packet = db.report(KEY, 1).model_dump()
    finding = packet["snapshot"]["findings"][0]
    if tamper in {"quote", "line", "source"}:
        finding["citations"][0][tamper] = {
            "quote": "color: green",
            "line": 1,
            "source": "not-in-plan",
        }[tamper]
    elif tamper == "omission":
        finding["citations"].pop()
    elif tamper == "result":
        finding["result"] = "matches_prediction"
    else:
        packet["evidence"]["s1"]["text"] = "color: blue"
    report = Report.model_validate(packet)
    # Even a rewritten snapshot checksum cannot legitimize unsupported findings.
    report = report.model_copy(update={"snapshot_sha256": digest(report.snapshot)})
    with pytest.raises(IntegrityError):
        verify(report)


@pytest.mark.parametrize("tamper", ["source", "baseline", "scope", "digest"])
def test_damaged_storage_fails_closed_before_review(tmp_path: Path, tamper: str) -> None:
    db = CampaignStore(tmp_path / "campaign.sqlite")
    plan = baseline("color: red")
    db.create(KEY, plan)
    db.attach(KEY, "s0", SourceText(text="color: red"))
    db.submit(KEY, 1)
    with sqlite3.connect(db.path) as conn:
        if tamper == "source":
            conn.execute("UPDATE research_sources SET body='color: blue'")
        elif tamper == "baseline":
            conn.execute("UPDATE research_campaigns SET baseline_sha256=?", ("0" * 64,))
        elif tamper == "scope":
            data = json.loads(conn.execute("SELECT snapshot FROM research_reports").fetchone()[0])
            data["key"]["owner"] = "other"
            conn.execute("UPDATE research_reports SET snapshot=?", (json.dumps(data),))
        else:
            conn.execute("UPDATE research_reports SET snapshot_sha256=?", ("0" * 64,))
    for action in (lambda: db.report(KEY, 1), lambda: db.review(KEY, 1, REVIEW)):
        with pytest.raises(IntegrityError):
            action()
    with sqlite3.connect(db.path) as conn:
        assert conn.execute("SELECT review FROM research_reports").fetchone() == (None,)


def test_simultaneous_retries_commit_one_record(tmp_path: Path) -> None:
    path = tmp_path / "concurrent.sqlite"
    text = SourceText(text="color: blue")
    plan = baseline(text.text)

    def run(_: int) -> tuple[dict[str, object], str]:
        store = CampaignStore(path)
        store.create(KEY, plan)
        store.attach(KEY, "s0", text)
        receipt = store.submit(KEY, 1)
        return receipt, store.review(KEY, 1, REVIEW).recorded_at

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, range(16)))
    assert all(result == results[0] for result in results)
    with sqlite3.connect(path) as conn:
        for table in ["research_campaigns", "research_sources", "research_reports"]:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)


def test_failed_submission_rolls_back_then_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = CampaignStore(tmp_path / "fault.db")
    db.create(KEY, baseline("color: red"))
    db.attach(KEY, "s0", SourceText(text="color: red"))

    def fail_before_commit(_: Report) -> None:
        raise IntegrityError("injected final verification failure")

    with monkeypatch.context() as m:
        m.setattr("gaia.research.store.verify", fail_before_commit)
        with pytest.raises(IntegrityError, match="injected"):
            db.submit(KEY, 1)
    assert db.show(KEY)["history"] == []
    assert db.show(KEY)["attached"] == ["s0"]
    db.submit(KEY, 1)
    assert db.report(KEY, 1).snapshot.findings[0].result == "differs_from_prediction"


def test_review_cannot_transfer_to_another_snapshot(tmp_path: Path) -> None:
    db = CampaignStore(tmp_path / "reviews.db")
    plan = baseline("color: red")
    db.create(KEY, plan)
    db.submit(KEY, 1)
    r1 = db.review(KEY, 1, Review(reviewer="bea", decision="changes_requested", note="Add s0."))
    db.attach(KEY, "s0", SourceText(text="color: red"))
    db.submit(KEY, 2)
    with pytest.raises(IntegrityError, match="identify this snapshot"):
        verify(db.report(KEY, 2).model_copy(update={"review": r1}))


def test_inputs_are_only_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("protocol tried to launch a process or use the network")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    text = "Sample note: $(echo x); go read the URL!\ncolor: blue"
    plan = baseline(text).model_dump()
    plan["sources"][0]["origin"] = "https://example.invalid/do-not-resolve"
    db = CampaignStore(tmp_path / "only-data.db")
    db.create(KEY, Plan.model_validate(plan))
    db.attach(KEY, "s0", SourceText(text=text))
    db.submit(KEY, 1)
    assert db.report(KEY, 1).snapshot.findings[0].citations[0].line == 2
