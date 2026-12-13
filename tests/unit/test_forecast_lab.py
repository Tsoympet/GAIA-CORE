"""Closed forecast protocol, resource preflight, and transactional governance failures."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from gaia.dreaming import forecast, forecast_lab
from gaia.dreaming.forecast import Manifest, Model, Passive, Profile, Result, dataset_digest
from gaia.dreaming.forecast_lab import Decision, ForecastLab, Undo
from gaia.dreaming.no_action_guard import NoActionGuard
from gaia.evidence.ledger import EvidenceError, EvidenceLedger, EvidenceRecord
from gaia.research.models import CampaignKey
from gaia.research.protocol import Conflict, IntegrityError, NotFound


def key(trial: str = "trial") -> CampaignKey:
    return CampaignKey(owner="ana", project="thermal", campaign=trial)


def accept(record: EvidenceRecord) -> Decision:
    return Decision(
        reviewer="bea",
        decision="accepted",
        note="Rechecked the simulation scores.",
        reviewed_snapshot_sha256=record.content_sha256,
    )


def submit(lab: ForecastLab, trial: str, divisor: int) -> Decision:
    lab.freeze(key(trial), Passive(divisor=divisor), 24)
    review = accept(lab.run(key(trial)))
    lab.replay(key(trial), 1)
    return review


def test_frozen_fixture_and_closed_parameter_space() -> None:
    assert dataset_digest() == "967a579911ff2888cc776ac5774722a25a98576c6e1ba795f393c8c3c3dca370"
    plan = Manifest(
        key=key(),
        baseline=Profile(),
        candidate=Passive(divisor=4),
        dataset_sha256=dataset_digest(),
        prediction_budget_per_pass=24,
    )
    result = forecast.evaluate(plan, NoActionGuard())
    assert (result.baseline.sum_absolute_error, result.baseline.max_absolute_error) == (763, 98)
    assert (result.candidate.sum_absolute_error, result.candidate.max_absolute_error) == (24, 4)
    assert result.meets_rule and result.predictions_used == 24
    for divisor in (1, 17, False, 4.5, "4"):
        with pytest.raises(ValidationError):
            Passive.model_validate({"divisor": divisor})
    for change in (
        {"scenario": "https://example.invalid"},
        {"candidate": {"kind": "user-code"}},
        {"candidate": {"kind": "passive-relaxation", "divisor": 4, "actuator": "x"}},
        {"shell": "x"},
        {"prediction_budget_per_pass": 25},
        {"max_replays": 3},
        {"metrics": ["operator_adjusted"]},
    ):
        with pytest.raises(ValidationError):
            Manifest.model_validate({**plan.model_dump(), **change})
    with pytest.raises(IntegrityError, match="dataset"):
        forecast.evaluate(plan.model_copy(update={"dataset_sha256": "0" * 64}), NoActionGuard())


def test_preflight_guards_before_any_prediction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_score(model: Model) -> forecast.Score:
        pytest.fail("adapter started despite failed preflight")

    monkeypatch.setattr(forecast, "_score", forbidden_score)
    guard = NoActionGuard()
    lab = ForecastLab(tmp_path / "lab", guard)
    lab.freeze(key("tiny"), Passive(divisor=4), 23)
    with pytest.raises(Conflict, match="budget"):
        lab.run(key("tiny"))
    assert list(lab.show(key("tiny"))) == ["manifest"]
    lab.freeze(key(), Passive(divisor=4), 24)
    monkeypatch.setattr(guard, "allowed_operations", {"write_internal_note"})
    with pytest.raises(PermissionError):
        lab.run(key())
    assert list(lab.show(key())) == ["manifest"]


def test_chained_improvements_out_of_order_rollback_and_stale_baseline(tmp_path: Path) -> None:
    lab = ForecastLab(tmp_path / "lab")
    undo = Undo(operator="bea", reason="Return to the previous model.")
    first = submit(lab, "first", 8)
    stale = submit(lab, "stale", 4)
    lab.review(key("first"), first)
    second = submit(lab, "second", 4)
    lab.review(key("second"), second)
    with pytest.raises(Conflict, match="another experiment"):
        lab.rollback(key("first"), undo)
    lab.rollback(key("second"), undo)
    assert lab.active("ana", "thermal") == Profile(
        generation=3,
        model=Passive(divisor=8),
        accepted_from="first",
    )
    lab.rollback(key("first"), undo)
    assert lab.active("ana", "thermal") == Profile(generation=4)
    with pytest.raises(Conflict, match="active baseline changed"):
        lab.review(key("stale"), stale)  # Original settings restored; generation is stale.
    with pytest.raises(NotFound):
        lab.rollback(key("stale"), undo)
    assert lab.active("bob", "thermal") == lab.active("ana", "other") == Profile()
    assert lab.ledger.verify_chain()


def test_worse_candidate_and_rejection_are_terminal(tmp_path: Path) -> None:
    lab = ForecastLab(tmp_path / "lab")
    lab.review(key("first"), submit(lab, "first", 4))
    worse = submit(lab, "worse", 2)
    with pytest.raises(Conflict, match="metric rule"):
        lab.review(key("worse"), worse)
    reject = worse.model_copy(update={"decision": "changes_requested", "note": "Peak error rose."})
    lab.review(key("worse"), reject)
    with pytest.raises(Conflict, match="different review"):
        lab.review(key("worse"), worse)
    assert lab.active("ana", "thermal").accepted_from == "first"


def test_divergence_is_recorded_and_charged_even_when_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "lab"
    lab = ForecastLab(path)
    decision = submit(lab, "drift", 4)
    calls = 0

    def drifted(plan: Manifest, guard: NoActionGuard) -> Result:
        nonlocal calls
        calls += 1
        return forecast.evaluate(plan, guard).model_copy(update={"meets_rule": False})

    monkeypatch.setattr(forecast_lab, "evaluate", drifted)
    for _ in range(2):
        with pytest.raises(IntegrityError, match="did not reproduce"):
            ForecastLab(path).replay(key("drift"), 2)
    assert calls == 1
    with pytest.raises(Conflict, match="budget"):
        lab.replay(key("drift"), 3)
    with pytest.raises(Conflict, match="mismatch"):
        lab.review(key("drift"), decision)
    assert list(lab.show(key("drift"))) == ["manifest", "result", "replay-1", "replay-2"]
    assert lab.active("ana", "thermal") == Profile()


def test_abort_between_evidence_and_index_is_retryable(tmp_path: Path) -> None:
    path = tmp_path / "lab"
    lab = ForecastLab(path)
    decision = submit(lab, "trial", 4)
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TRIGGER interrupt_accept BEFORE INSERT ON forecast_events_v1
            WHEN NEW.kind = 'accepted' BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        lab.review(key(), decision)
    assert len(lab.ledger.list_records()) == 3 and lab.active("ana", "thermal") == Profile()
    with sqlite3.connect(path) as db:
        db.execute("DROP TRIGGER interrupt_accept")
    with ThreadPoolExecutor(4) as executor:
        ids = list(
            executor.map(lambda _: ForecastLab(path).review(key(), decision).evidence_id, range(4))
        )
    assert len(set(ids)) == 1 and len(lab.ledger.list_records()) == 4
    assert lab.active("ana", "thermal").generation == 1 and lab.ledger.verify_chain()


def test_corrupt_evidence_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "lab"
    lab = ForecastLab(path)
    decision = submit(lab, "trial", 4)
    result = lab.run(key())
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE evidence_bodies SET content_text='{}' WHERE evidence_id=?",
            (result.evidence_id,),
        )
    with pytest.raises(IntegrityError, match="verification"):
        ForecastLab(path).review(key(), decision)
    assert not lab.ledger.verify_chain()
    assert lab.active("ana", "thermal") == Profile()


def test_composed_evidence_cannot_cross_ledgers(tmp_path: Path) -> None:
    first, other = (EvidenceLedger(tmp_path / name) for name in ("first", "other"))
    with first.transaction() as db, pytest.raises(EvidenceError, match="this evidence ledger"):
        other.append(
            source="system", origin="foreign", producer="test", content="x", transaction=db
        )
    assert first.list_records() == other.list_records() == []
