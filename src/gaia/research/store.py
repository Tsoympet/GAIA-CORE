"""Scoped append-only campaign inputs and versioned submissions in SQLite."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from gaia.research.models import (
    CampaignKey,
    Plan,
    RecordedReview,
    Report,
    Review,
    Snapshot,
    SourceText,
)
from gaia.research.protocol import Conflict, IntegrityError, NotFound, digest, reproduce, verify

DEFAULT_RESEARCH_DB = Path(".gaia/research.sqlite3")

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS research_campaigns (
    id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL, project TEXT NOT NULL, campaign TEXT NOT NULL,
    baseline TEXT NOT NULL, baseline_sha256 TEXT NOT NULL,
    UNIQUE(owner, project, campaign)
);
CREATE TABLE IF NOT EXISTS research_sources (
    campaign_id INTEGER NOT NULL REFERENCES research_campaigns(id),
    source TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(campaign_id, source)
);
CREATE TABLE IF NOT EXISTS research_reports (
    campaign_id INTEGER NOT NULL REFERENCES research_campaigns(id),
    revision INTEGER NOT NULL, snapshot TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL,
    submitted_at TEXT NOT NULL, review TEXT,
    PRIMARY KEY(campaign_id, revision)
);
COMMIT;
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class CampaignStore:
    def __init__(self, path: Path = DEFAULT_RESEARCH_DB) -> None:
        self.path = path

    @contextmanager
    def _db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_campaigns'"
            ).fetchone():
                db.executescript(_SCHEMA)
            # The state check and its write must serialize, including across CLI/API processes.
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield db
            except ValidationError as exc:
                raise IntegrityError("stored research record failed validation") from exc

    @staticmethod
    def _campaign(db: sqlite3.Connection, key: CampaignKey) -> tuple[int, Plan]:
        row = db.execute(
            "SELECT * FROM research_campaigns WHERE owner=? AND project=? AND campaign=?",
            (key.owner, key.project, key.campaign),
        ).fetchone()
        if row is None:
            raise NotFound("unknown campaign in this scope")
        plan = Plan.model_validate_json(row["baseline"])
        if digest(plan) != row["baseline_sha256"]:
            raise IntegrityError("baseline digest mismatch")
        return int(row["id"]), plan

    def create(self, key: CampaignKey, plan: Plan) -> dict[str, str]:
        with self._db(write=True) as db:
            db.execute(
                """INSERT INTO research_campaigns
                   (owner, project, campaign, baseline, baseline_sha256) VALUES (?,?,?,?,?)
                   ON CONFLICT(owner, project, campaign) DO NOTHING""",
                (key.owner, key.project, key.campaign, plan.model_dump_json(), digest(plan)),
            )
            _, saved = self._campaign(db, key)
            if plan != saved:
                raise Conflict("campaign id already has a different frozen baseline")
            return {"campaign": key.campaign, "baseline_sha256": digest(saved)}

    @staticmethod
    def _latest(db: sqlite3.Connection, cid: int) -> sqlite3.Row | None:
        return db.execute(  # type: ignore[no-any-return]
            "SELECT * FROM research_reports WHERE campaign_id=? ORDER BY revision DESC LIMIT 1",
            (cid,),
        ).fetchone()

    @staticmethod
    def _state(row: sqlite3.Row | None) -> str:
        if row is None:
            return "collecting"
        if row["review"] is None:
            return "pending_review"
        return RecordedReview.model_validate_json(row["review"]).decision

    @staticmethod
    def _sources(
        db: sqlite3.Connection, cid: int, only: list[str] | None = None
    ) -> dict[str, SourceText]:
        return {
            row["source"]: SourceText(text=row["body"])
            for row in db.execute(
                "SELECT source,body FROM research_sources WHERE campaign_id=?", (cid,)
            )
            if only is None or row["source"] in only
        }

    def attach(self, key: CampaignKey, source: str, document: SourceText) -> dict[str, str]:
        with self._db(write=True) as db:
            cid, plan = self._campaign(db, key)
            spec = next((s for s in plan.sources if s.id == source), None)
            if spec is None:
                raise NotFound("source is not declared in this campaign")
            if document.digest() != spec.sha256:
                raise Conflict("source bytes do not match the frozen SHA-256")
            existing = db.execute(
                "SELECT body FROM research_sources WHERE campaign_id=? AND source=?", (cid, source)
            ).fetchone()
            if existing is not None:
                if existing["body"] != document.text:
                    raise IntegrityError("stored source differs from verified input")
            else:
                if self._state(self._latest(db, cid)) not in {"collecting", "changes_requested"}:
                    raise Conflict("collection is closed for this revision")
                db.execute(
                    "INSERT INTO research_sources VALUES (?,?,?)", (cid, source, document.text)
                )
            return {"source": source, "sha256": spec.sha256}

    @staticmethod
    def _row(db: sqlite3.Connection, cid: int, revision: int) -> sqlite3.Row | None:
        return db.execute(  # type: ignore[no-any-return]
            "SELECT * FROM research_reports WHERE campaign_id=? AND revision=?", (cid, revision)
        ).fetchone()

    def submit(self, key: CampaignKey, revision: int) -> dict[str, object]:
        with self._db(write=True) as db:
            cid, plan = self._campaign(db, key)
            row = self._row(db, cid, revision)
            if row is None:
                prior = self._latest(db, cid)
                if revision != (prior["revision"] + 1 if prior else 1):
                    raise Conflict("submit the next consecutive revision, starting at 1")
                if self._state(prior) not in {"collecting", "changes_requested"}:
                    raise Conflict("a new revision requires a changes_requested review")
                snapshot = reproduce(key, revision, plan, self._sources(db, cid))
                if (
                    prior
                    and snapshot.attached
                    == Snapshot.model_validate_json(prior["snapshot"]).attached
                ):
                    raise Conflict("attach additional planned evidence before resubmitting")
                db.execute(
                    "INSERT INTO research_reports VALUES (?,?,?,?,?,NULL)",
                    (cid, revision, snapshot.model_dump_json(), digest(snapshot), _now()),
                )
                row = self._row(db, cid, revision)
            assert row is not None
            report = self._report(db, key, cid, plan, row)
            return {
                "revision": revision,
                "snapshot_sha256": report.snapshot_sha256,
                "submitted_at": report.submitted_at,
            }

    def _report(
        self, db: sqlite3.Connection, key: CampaignKey, cid: int, plan: Plan, row: sqlite3.Row
    ) -> Report:
        snapshot = Snapshot.model_validate_json(row["snapshot"])
        if snapshot.key != key or snapshot.revision != row["revision"]:
            raise IntegrityError("report scope or revision mismatch")
        report = Report(
            baseline=plan,
            snapshot=snapshot,
            evidence=self._sources(db, cid, snapshot.attached),
            snapshot_sha256=row["snapshot_sha256"],
            submitted_at=row["submitted_at"],
            review=(
                RecordedReview.model_validate_json(row["review"])
                if row["review"] is not None
                else None
            ),
        )
        verify(report)
        return report

    def report(self, key: CampaignKey, revision: int) -> Report:
        with self._db() as db:
            cid, plan = self._campaign(db, key)
            row = self._row(db, cid, revision)
            if row is None:
                raise NotFound("unknown report revision")
            return self._report(db, key, cid, plan, row)

    def review(self, key: CampaignKey, revision: int, decision: Review) -> RecordedReview:
        with self._db(write=True) as db:
            cid, plan = self._campaign(db, key)
            row = self._row(db, cid, revision)
            if row is None:
                raise NotFound("unknown report revision")
            report = self._report(db, key, cid, plan, row)
            if decision.reviewer == key.owner:
                raise Conflict("reviewer must be distinct from the campaign owner")
            if report.review is not None:
                if (
                    report.review.model_dump(include=set(Review.model_fields))
                    != decision.model_dump()
                ):
                    raise Conflict("revision already has a different review")
                return report.review
            review = RecordedReview(
                **decision.model_dump(),
                recorded_at=_now(),
                reviewed_snapshot_sha256=report.snapshot_sha256,
            )
            db.execute(
                "UPDATE research_reports SET review=? WHERE campaign_id=? AND revision=?",
                (review.model_dump_json(), cid, revision),
            )
            return review

    def list_campaigns(self, owner: str, project: str) -> list[str]:
        with self._db() as db:
            return [
                r[0]
                for r in db.execute(
                    "SELECT campaign FROM research_campaigns WHERE owner=? AND project=? "
                    "ORDER BY campaign",
                    (owner, project),
                )
            ]

    def show(self, key: CampaignKey) -> dict[str, object]:
        with self._db() as db:
            cid, plan = self._campaign(db, key)
            attached = {
                r[0]
                for r in db.execute(
                    "SELECT source FROM research_sources WHERE campaign_id=?",
                    (cid,),
                )
            }
            history = [
                {
                    "revision": r["revision"],
                    "snapshot_sha256": r["snapshot_sha256"],
                    "state": self._state(r),
                }
                for r in db.execute(
                    "SELECT revision,snapshot_sha256,review FROM research_reports "
                    "WHERE campaign_id=? ORDER BY revision",
                    (cid,),
                )
            ]
            return {
                "key": key.model_dump(),
                "baseline": plan.model_dump(),
                "state": self._state(self._latest(db, cid)),
                "history": history,
                "attached": [s.id for s in plan.sources if s.id in attached],
            }
