"""Workspace-scoped, transactional project changes in the workspace SQLite file."""

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from gaia.workspaces.project_models import (
    Change,
    Content,
    CreateLink,
    CreateRecord,
    Decision,
    Kind,
    PinReport,
    ProjectLink,
    ProjectRecord,
    RecordDetail,
    ReportPin,
    Requirement,
    ReviseRecord,
)


class ProjectNotFound(LookupError):
    """Workspace or record is absent in this scope."""


class ProjectConflict(ValueError):
    """Stale revision or inconsistent retry."""


class InvalidChange(ValueError):
    """Well-formed request that violates a graph invariant."""


# Every revision has its original content. Looking up "latest" never overwrites history.
_EVENTS = """
    SELECT c.*, n.created_at FROM project_changes c
    JOIN project_nodes n USING(workspace_id, record_id, kind)
"""
_DETAIL_KEY = {"requirement": "acceptance", "decision": "rationale", "evidence": "source"}
_PINS = (
    "SELECT pin_id, workspace_id, record_id, evidence_revision, owner, project, campaign,"
    " revision, snapshot_sha256, created_at FROM project_report_pins"
    " WHERE workspace_id=? AND record_id=?"
)


def _detail_text(content: Content) -> str:
    if isinstance(content, Requirement):
        return content.acceptance
    if isinstance(content, Decision):
        return content.rationale
    return content.source


def _record(row: sqlite3.Row) -> ProjectRecord:
    return ProjectRecord.model_validate(
        {
            "workspace_id": row["workspace_id"],
            "record_id": row["record_id"],
            "revision": row["revision"],
            "created_at": row["created_at"],
            "updated_at": row["at"],
            "content": {
                "kind": row["kind"],
                "title": row["title"],
                "description": row["description"],
                _DETAIL_KEY[row["kind"]]: row["detail"],
            },
        }
    )


def _link(row: sqlite3.Row) -> ProjectLink:
    return ProjectLink(
        source_id=row["record_id"],
        target_id=row["target_id"],
        relation=row["relation"],
        created_at=row["at"],
    )


def _latest(db: sqlite3.Connection, workspace_id: str, record_id: UUID) -> ProjectRecord:
    row = db.execute(
        _EVENTS + " WHERE c.workspace_id=? AND c.record_id=? AND revision IS NOT NULL"
        " ORDER BY revision DESC LIMIT 1",
        (workspace_id, str(record_id)),
    ).fetchone()
    if row is None:
        raise ProjectNotFound("record not found in workspace")
    return _record(row)


def _evidence(db: sqlite3.Connection, workspace_id: str, record_id: UUID) -> ProjectRecord:
    record = _latest(db, workspace_id, record_id)
    if record.content.kind != "evidence":
        raise InvalidChange("only evidence records can cite research reports")
    return record


class SQLiteProjectStore:
    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        self._connect = connect

    @contextmanager
    def _transaction(
        self, workspace_id: str, *, write: bool = False
    ) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if not db.execute(
                "SELECT 1 FROM workspaces WHERE workspace_id=?", (workspace_id,)
            ).fetchone():
                raise ProjectNotFound("workspace not found")
            yield db

    def create(self, workspace_id: str, request: CreateRecord) -> ProjectRecord:
        return self._write_revision(workspace_id, request, None, 0)

    def revise(self, workspace_id: str, record_id: UUID, request: ReviseRecord) -> ProjectRecord:
        return self._write_revision(workspace_id, request, record_id, request.expected_revision)

    def _write_revision(
        self,
        workspace_id: str,
        request: CreateRecord,
        record_id: UUID | None,
        expected: int,
    ) -> ProjectRecord:
        content = request.content
        with self._transaction(workspace_id, write=True) as db:
            replay = db.execute(
                _EVENTS + " WHERE c.workspace_id=? AND operation_id=?",
                (workspace_id, str(request.operation_id)),
            ).fetchone()
            if replay is not None:
                previous = _record(replay)
                if (
                    previous.content != content
                    or previous.revision != expected + 1
                    or (record_id is not None and record_id != previous.record_id)
                ):
                    raise ProjectConflict("operation_id already used for a different change")
                return previous

            now = datetime.now(UTC)
            if record_id is None:
                record_id = uuid4()
                created_at = now
                db.execute(
                    "INSERT INTO project_nodes(workspace_id,record_id,kind,created_at)"
                    " VALUES (?,?,?,?)",
                    (workspace_id, str(record_id), content.kind, now.isoformat()),
                )
            else:
                current = _latest(db, workspace_id, record_id)
                if expected != current.revision:
                    raise ProjectConflict(f"stale revision; current revision is {current.revision}")
                if current.content.kind != content.kind:
                    raise InvalidChange("record kind cannot change")
                if current.content == content:
                    raise InvalidChange("revision does not change content")
                created_at = current.created_at
            db.execute(
                "INSERT INTO project_changes(workspace_id,record_id,kind,at,operation_id,"
                "revision,title,description,detail) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    workspace_id,
                    str(record_id),
                    content.kind,
                    now.isoformat(),
                    str(request.operation_id),
                    expected + 1,
                    content.title,
                    content.description,
                    _detail_text(content),
                ),
            )
            return ProjectRecord(
                workspace_id=workspace_id,
                record_id=record_id,
                revision=expected + 1,
                content=content,
                created_at=created_at,
                updated_at=now,
            )

    def list_records(
        self,
        workspace_id: str,
        *,
        kind: Kind | None = None,
        q: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> list[ProjectRecord]:
        if not 1 <= limit <= 200 or offset < 0:
            raise InvalidChange("invalid record page")
        # Select the current revisions *before* applying text filters. Wildcards are literal.
        sql = """
            SELECT c.*, n.created_at FROM project_nodes n JOIN project_changes c
            ON c.sequence=(
                SELECT sequence FROM project_changes r
                WHERE r.workspace_id=n.workspace_id AND r.record_id=n.record_id
                  AND revision IS NOT NULL ORDER BY revision DESC LIMIT 1
            ) WHERE n.workspace_id=?
        """
        args: list[str | int] = [workspace_id]
        if kind is not None:
            sql += " AND c.kind=?"
            args.append(kind)
        if q:
            sql += (
                " AND (instr(project_fold(title),?) OR instr(project_fold(description),?)"
                " OR instr(project_fold(detail),?))"
            )
            args.extend([q.casefold()] * 3)
        with self._transaction(workspace_id) as db:
            db.create_function("project_fold", 1, str.casefold, deterministic=True)
            rows = db.execute(
                sql + " ORDER BY n.created_at, n.record_id LIMIT ? OFFSET ?", (*args, limit, offset)
            )
            return [_record(row) for row in rows]

    def inspect(self, workspace_id: str, record_id: UUID) -> RecordDetail:
        with self._transaction(workspace_id) as db:
            record = _latest(db, workspace_id, record_id)
            rows = db.execute(
                "SELECT * FROM project_changes WHERE workspace_id=? AND target_id IS NOT NULL"
                " AND (record_id=? OR target_id=?) ORDER BY sequence",
                (workspace_id, str(record_id), str(record_id)),
            )
            return RecordDetail(record=record, links=[_link(row) for row in rows])

    def link(self, workspace_id: str, request: CreateLink) -> ProjectLink:
        with self._transaction(workspace_id, write=True) as db:
            source = _latest(db, workspace_id, request.source_id)
            target = _latest(db, workspace_id, request.target_id)
            pair = (source.content.kind, request.relation, target.content.kind)
            if pair not in {
                ("decision", "addresses", "requirement"),
                ("evidence", "supports", "decision"),
                ("evidence", "supports", "requirement"),
            }:
                raise InvalidChange("invalid source or target kind for this relation")
            key = (workspace_id, str(request.source_id), str(request.target_id), request.relation)
            previous = db.execute(
                "SELECT * FROM project_changes"
                " WHERE workspace_id=? AND record_id=? AND target_id=? AND relation=?",
                key,
            ).fetchone()
            if previous is not None:
                return _link(previous)
            now = datetime.now(UTC)
            db.execute(
                "INSERT INTO project_changes(workspace_id,record_id,target_id,relation,"
                "kind,target_kind,at) VALUES (?,?,?,?,?,?,?)",
                (*key, source.content.kind, target.content.kind, now.isoformat()),
            )
            return ProjectLink(**request.model_dump(), created_at=now)

    def pin_report(self, workspace_id: str, record_id: UUID, request: PinReport) -> ReportPin:
        """Attach an already verified research snapshot to the displayed evidence revision."""
        with self._transaction(workspace_id, write=True) as db:
            record = _evidence(db, workspace_id, record_id)
            identity = (
                workspace_id,
                str(record_id),
                request.evidence_revision,
                request.owner,
                request.project,
                request.campaign,
                request.revision,
            )
            previous = db.execute(
                _PINS + " AND evidence_revision=? AND owner=? AND project=?"
                " AND campaign=? AND revision=?",
                identity,
            ).fetchone()
            if previous is not None:
                pin = ReportPin.model_validate(dict(previous))
                if pin.snapshot_sha256 != request.snapshot_sha256:
                    raise ProjectConflict("a different digest was pinned for this revision")
                return pin
            if record.revision != request.evidence_revision:
                raise ProjectConflict(
                    f"stale evidence revision; current revision: {record.revision}"
                )
            pin = ReportPin(
                **request.model_dump(),
                workspace_id=workspace_id,
                record_id=record_id,
                pin_id=uuid4(),
                created_at=datetime.now(UTC),
            )
            db.execute(
                "INSERT INTO project_report_pins (workspace_id,record_id,evidence_revision,"
                "owner,project,campaign,revision,snapshot_sha256,pin_id,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (*identity, pin.snapshot_sha256, str(pin.pin_id), pin.created_at.isoformat()),
            )
            return pin

    def report_pins(self, workspace_id: str, record_id: UUID) -> list[ReportPin]:
        with self._transaction(workspace_id) as db:
            _evidence(db, workspace_id, record_id)
            rows = db.execute(
                _PINS + " ORDER BY evidence_revision, created_at, pin_id",
                (workspace_id, str(record_id)),
            )
            return [ReportPin.model_validate(dict(row)) for row in rows]

    def get_report_pin(self, workspace_id: str, record_id: UUID, pin_id: UUID) -> ReportPin:
        with self._transaction(workspace_id) as db:
            row = db.execute(
                _PINS + " AND pin_id=?", (workspace_id, str(record_id), str(pin_id))
            ).fetchone()
            if row is None:
                raise ProjectNotFound("report pin not found for this evidence record")
            return ReportPin.model_validate(dict(row))

    def history(
        self,
        workspace_id: str,
        *,
        record_id: UUID | None = None,
        before: int | None = None,
        limit: int = 100,
    ) -> list[Change]:
        if not 1 <= limit <= 200 or (before is not None and before <= 0):
            raise InvalidChange("invalid history page")
        sql = _EVENTS + " WHERE c.workspace_id=?"
        args: list[str | int] = [workspace_id]
        with self._transaction(workspace_id) as db:
            if record_id is not None:
                _latest(db, workspace_id, record_id)
                sql += " AND (c.record_id=? OR target_id=?)"
                args.extend([str(record_id)] * 2)
            if before is not None:
                sql += " AND sequence<?"
                args.append(before)
            rows = db.execute(sql + " ORDER BY sequence DESC LIMIT ?", (*args, limit))
            return [
                Change(
                    sequence=row["sequence"],
                    at=row["at"],
                    action=(
                        "linked"
                        if row["target_id"]
                        else "created"
                        if row["revision"] == 1
                        else "revised"
                    ),
                    record=None if row["target_id"] else _record(row),
                    link=_link(row) if row["target_id"] else None,
                )
                for row in rows
            ]
