"""Operator-driven lab. The only writable configuration selects a *simulation* forecast."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from pydantic import Field, TypeAdapter

from gaia.dreaming.forecast import (
    Budget,
    Manifest,
    Passive,
    Profile,
    Result,
    dataset_digest,
    evaluate,
)
from gaia.dreaming.no_action_guard import IdleOperation, NoActionGuard
from gaia.evidence.codec import canonical_json
from gaia.evidence.ledger import EvidenceError, EvidenceLedger, EvidenceRecord
from gaia.research.models import CampaignKey, Digest, Key, Label, Record, RecordedReview, Review
from gaia.research.protocol import Conflict, IntegrityError, NotFound, digest

DEFAULT_LAB_DB = Path(".gaia/forecast-lab.sqlite3")


class Replay(Record):
    number: int = Field(strict=True, ge=1, le=2)
    expected_sha256: Digest
    observed_sha256: Digest
    predictions_used: int

    @property
    def matches(self) -> bool:
        return self.expected_sha256 == self.observed_sha256


class Decision(Review):
    reviewed_snapshot_sha256: Digest


class Reviewed(RecordedReview):
    active_after: Profile | None


class Undo(Record):
    operator: Key
    reason: Label


class RolledBack(Undo):
    reviewed_snapshot_sha256: Digest
    active_after: Profile


def _body[T: Record](record: EvidenceRecord, schema: type[T]) -> T:
    if record.content_text is None:
        raise IntegrityError("evidence body is unavailable")
    return schema.model_validate_json(record.content_text)


def receipt(record: EvidenceRecord) -> dict[str, object]:
    if record.content_text is None:
        raise IntegrityError("evidence body is unavailable")
    return {
        "evidence_id": record.evidence_id,
        "sha256": record.content_sha256,
        "recorded_at": record.created_at.isoformat(),
        "body": json.loads(record.content_text),
    }


class ForecastLab:
    def __init__(self, path: Path = DEFAULT_LAB_DB, guard: NoActionGuard | None = None) -> None:
        self.guard = guard or NoActionGuard()
        self.ledger = EvidenceLedger(path)
        # An append-only index, not a second copy of the active configuration or evidence.
        with self.ledger.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS forecast_events_v1 (
                    seq INTEGER PRIMARY KEY,
                    owner TEXT NOT NULL, project TEXT NOT NULL, trial TEXT NOT NULL,
                    kind TEXT NOT NULL, evidence_id TEXT NOT NULL UNIQUE,
                    UNIQUE(owner, project, trial, kind)
                )""")
            db.execute("""
                CREATE INDEX IF NOT EXISTS forecast_profile_history_v1
                ON forecast_events_v1 (owner, project, seq DESC)
                WHERE kind IN ('accepted', 'rollback')""")

    @staticmethod
    def _origin(key: CampaignKey, kind: str) -> str:
        return f"forecast-lab/{key.owner}/{key.project}/{key.campaign}/{kind}"

    def _find(self, db: sqlite3.Connection, key: CampaignKey, kind: str) -> EvidenceRecord | None:
        row = db.execute(
            """SELECT evidence_id FROM forecast_events_v1
               WHERE owner=? AND project=? AND trial=? AND kind=?""",
            (key.owner, key.project, key.campaign, kind),
        ).fetchone()
        if row is None:
            return None
        try:
            record = self.ledger.verified_record(db, row["evidence_id"])
        except EvidenceError as exc:
            raise IntegrityError("experiment evidence failed verification") from exc
        if record.origin != self._origin(key, kind):
            raise IntegrityError("evidence scope or event mismatch")
        return record

    def _get(self, db: sqlite3.Connection, key: CampaignKey, kind: str) -> EvidenceRecord:
        record = self._find(db, key, kind)
        if record is None:
            raise NotFound(f"no {kind} in this experiment")
        return record

    def _record(
        self,
        db: sqlite3.Connection,
        key: CampaignKey,
        kind: str,
        data: Record,
        *,
        parent: EvidenceRecord | None = None,
        operator: bool = False,
    ) -> EvidenceRecord:
        self.guard.require(IdleOperation.WRITE_INTERNAL_NOTE)
        record = self.ledger.append(
            source="operator" if operator else "system",
            origin=self._origin(key, kind),
            producer="gaia.room-forecast-v1",
            content=canonical_json(data.model_dump(mode="json")),
            mime_type="application/json",
            execution_id=key.campaign,
            relationship=f"simulation-{kind}",
            parent_evidence_id=parent.evidence_id if parent else None,
            transaction=db,
        )
        db.execute(
            """INSERT INTO forecast_events_v1 (owner, project, trial, kind, evidence_id)
               VALUES (?,?,?,?,?)""",
            (key.owner, key.project, key.campaign, kind, record.evidence_id),
        )
        return record

    def _active(self, db: sqlite3.Connection, owner: str, project: str) -> Profile:
        row = db.execute(
            """SELECT trial, kind FROM forecast_events_v1 WHERE owner=? AND project=?
               AND kind IN ('accepted','rollback') ORDER BY seq DESC LIMIT 1""",
            (owner, project),
        ).fetchone()
        if row is None:
            return Profile()
        key = CampaignKey(owner=owner, project=project, campaign=row["trial"])
        record = self._get(db, key, row["kind"])
        if row["kind"] == "rollback":
            return _body(record, RolledBack).active_after
        active = _body(record, Reviewed).active_after
        if active is None:
            raise IntegrityError("accepted review is missing its simulation config")
        return active

    def active(self, owner: str, project: str) -> Profile:
        with self.ledger.transaction() as db:
            return self._active(db, owner, project)

    def freeze(self, key: CampaignKey, candidate: Passive, budget: int) -> EvidenceRecord:
        limit = TypeAdapter(Budget).validate_python(budget)
        with self.ledger.transaction() as db:
            existing = self._find(db, key, "manifest")
            if existing is not None:
                saved = _body(existing, Manifest)
                if candidate != saved.candidate or limit != saved.prediction_budget_per_pass:
                    raise Conflict("experiment id already has a different frozen plan")
                return existing
            manifest = Manifest(
                key=key,
                baseline=self._active(db, key.owner, key.project),
                candidate=candidate,
                dataset_sha256=dataset_digest(),
                prediction_budget_per_pass=limit,
            )
            return self._record(db, key, "manifest", manifest, operator=True)

    def run(self, key: CampaignKey) -> EvidenceRecord:
        with self.ledger.transaction() as db:
            plan = self._get(db, key, "manifest")
            saved = self._find(db, key, "result")
            if saved is not None:
                return saved
            result = evaluate(_body(plan, Manifest), self.guard)
            return self._record(db, key, "result", result, parent=plan)

    def replay(self, key: CampaignKey, number: int) -> EvidenceRecord:
        with self.ledger.transaction() as db:
            plan = _body(self._get(db, key, "manifest"), Manifest)
            if type(number) is not int or not 1 <= number <= plan.max_replays:
                raise Conflict("replay number exceeds the frozen two-replay budget")
            original = self._get(db, key, "result")
            saved = self._find(db, key, f"replay-{number}")
            if saved is None:
                if number > 1 and self._find(db, key, "replay-1") is None:
                    raise Conflict("use consecutive replay numbers, starting at 1")
                reproduced = evaluate(plan, self.guard)
                record = Replay(
                    number=number,
                    expected_sha256=original.content_sha256,
                    observed_sha256=digest(reproduced),
                    predictions_used=reproduced.predictions_used,
                )
                saved = self._record(db, key, f"replay-{number}", record, parent=original)
        # A completed but *divergent* replay also consumes its slot and remains auditable.
        if not _body(saved, Replay).matches:
            raise IntegrityError(
                "replay did not reproduce the frozen result; see show for evidence"
            )
        return saved

    def _review(self, db: sqlite3.Connection, key: CampaignKey) -> EvidenceRecord | None:
        return self._find(db, key, "accepted") or self._find(db, key, "changes_requested")

    def review(self, key: CampaignKey, request: Decision) -> EvidenceRecord:
        with self.ledger.transaction() as db:
            if request.reviewer == key.owner:
                raise Conflict("reviewer must be distinct from the experiment owner")
            result = self._get(db, key, "result")
            if result.content_sha256 != request.reviewed_snapshot_sha256:
                raise Conflict("review digest does not identify this result")
            prior = self._review(db, key)
            if prior is not None:
                saved = _body(prior, Reviewed)
                if saved.model_dump(include=set(Decision.model_fields)) != request.model_dump():
                    raise Conflict("experiment already has a different review")
                return prior
            active = None
            if request.decision == "accepted":
                plan = _body(self._get(db, key, "manifest"), Manifest)
                for number in range(1, plan.max_replays + 1):
                    replay = self._find(db, key, f"replay-{number}")
                    if replay is None:
                        if number == 1:
                            raise Conflict("acceptance requires a matching replay")
                        break
                    check = _body(replay, Replay)
                    if not check.matches or check.expected_sha256 != result.content_sha256:
                        raise Conflict("acceptance refused: replay mismatch")
                if not _body(result, Result).meets_rule:
                    raise Conflict("candidate failed the frozen metric rule")
                if self._active(db, key.owner, key.project) != plan.baseline:
                    raise Conflict("active baseline changed; freeze a fresh experiment")
                active = Profile(
                    generation=plan.baseline.generation + 1,
                    model=plan.candidate,
                    accepted_from=key.campaign,
                )
            decision = Reviewed(
                **request.model_dump(),
                recorded_at=datetime.now(UTC).isoformat(),
                active_after=active,
            )
            return self._record(db, key, request.decision, decision, parent=result, operator=True)

    def rollback(self, key: CampaignKey, request: Undo) -> EvidenceRecord:
        with self.ledger.transaction() as db:
            prior = self._find(db, key, "rollback")
            if prior is not None:
                if (
                    _body(prior, RolledBack).model_dump(include=set(Undo.model_fields))
                    != request.model_dump()
                ):
                    raise Conflict("experiment already has a different rollback")
                return prior
            accepted = self._get(db, key, "accepted")
            current = self._active(db, key.owner, key.project)
            if current.accepted_from != key.campaign:
                raise Conflict("cannot roll back another experiment's active config")
            baseline = _body(self._get(db, key, "manifest"), Manifest).baseline
            event = RolledBack(
                **request.model_dump(),
                reviewed_snapshot_sha256=_body(accepted, Reviewed).reviewed_snapshot_sha256,
                active_after=Profile(
                    generation=current.generation + 1,
                    model=baseline.model,
                    accepted_from=baseline.accepted_from,
                ),
            )
            return self._record(db, key, "rollback", event, parent=accepted, operator=True)

    def show(self, key: CampaignKey) -> dict[str, object]:
        with self.ledger.transaction() as db:
            self._get(db, key, "manifest")
            kinds = db.execute(
                """SELECT kind FROM forecast_events_v1 WHERE owner=? AND project=? AND trial=?
                   ORDER BY seq""",
                (key.owner, key.project, key.campaign),
            )
            return {r["kind"]: receipt(self._get(db, key, r["kind"])) for r in kinds}
