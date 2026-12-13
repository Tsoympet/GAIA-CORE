"""Version-pinned local transformations with atomic lifecycle and receipts."""

import hashlib
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from gaia.security.permission_manager import Permission, PermissionManager
from gaia.skills.manifest import (
    MAX_TEXT_BYTES,
    TRUSTED_KEYS,
    Manifest,
    SkillConflict,
    SkillError,
    SkillMissing,
    Verified,
    check_ref,
    check_request_id,
    verify,
)

DEFAULT_SKILLS_DB = Path(".gaia/skills.sqlite3")
_APP_ID = 0x47534B31  # GSK1; a separate, single-purpose SQLite file.
_CITATION = re.compile(r"\[[1-9][0-9]{0,5}\]")


class SkillInfo(BaseModel):
    manifest: Manifest
    digest: str
    installed_at: str
    revoked_at: str | None


class Receipt(BaseModel):
    request_id: str
    ref: str
    manifest_sha256: str
    input_sha256: str
    input_bytes: int
    citation_count: int
    completed_at: str


def resource(ref: str) -> str:
    return f"skill:{check_ref(ref)}"


class SkillRegistry:
    """Local operator store; neither the manifest nor invocation selects any path or key."""

    def __init__(
        self, path: Path, permissions: PermissionManager, keys: Mapping[str, bytes] = TRUSTED_KEYS
    ) -> None:
        if str(path) == ":memory:":
            raise SkillError("a durable skills database path is required")
        self.path = path
        self.permissions = permissions
        self._keys = dict(keys)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction(write=True) as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if app_id == _APP_ID and version == 1:
                return
            if app_id or version or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise SkillError("not a supported GAIA skills database")
            db.execute(f"PRAGMA application_id={_APP_ID}")
            db.execute("""CREATE TABLE skills(
                ref TEXT PRIMARY KEY NOT NULL, envelope BLOB NOT NULL, digest TEXT NOT NULL,
                installed_at TEXT NOT NULL, revoked_at TEXT)""")
            db.execute("""CREATE TABLE receipts(
                request_id TEXT PRIMARY KEY NOT NULL, ref TEXT NOT NULL REFERENCES skills(ref),
                manifest_sha256 TEXT NOT NULL, input_sha256 TEXT NOT NULL, input_bytes INTEGER
                NOT NULL, citation_count INTEGER NOT NULL, completed_at TEXT NOT NULL)""")
            db.execute("PRAGMA user_version=1")

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, isolation_level=None, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def install(self, raw: bytes) -> SkillInfo:
        signed = verify(raw, self._keys)
        ref = signed.manifest.ref
        with self._transaction(write=True) as db:
            self.permissions.require(
                Permission.PACKAGE_INSTALL, resource(ref), actor="skill-install"
            )
            row = db.execute("SELECT * FROM skills WHERE ref=?", (ref,)).fetchone()
            if row:
                info = self._info(row)
                if info.revoked_at is not None:
                    raise SkillConflict("revoked skill version cannot be reinstalled")
                if info.digest != signed.digest:
                    raise SkillConflict("skill version is immutable")
                return info
            now = datetime.now(UTC).isoformat()
            db.execute("INSERT INTO skills VALUES(?,?,?,?,NULL)", (ref, raw, signed.digest, now))
            return SkillInfo(
                manifest=signed.manifest, digest=signed.digest, installed_at=now, revoked_at=None
            )

    def _verified(self, row: sqlite3.Row) -> Verified:
        raw = row["envelope"]
        if not isinstance(raw, bytes):
            raise SkillError("invalid stored skill envelope")
        signed = verify(raw, self._keys)
        if signed.manifest.ref != row["ref"] or signed.digest != row["digest"]:
            raise SkillError("stored skill identity or digest mismatch")
        return signed

    def _info(self, row: sqlite3.Row) -> SkillInfo:
        signed = self._verified(row)
        return SkillInfo(
            manifest=signed.manifest,
            digest=signed.digest,
            installed_at=row["installed_at"],
            revoked_at=row["revoked_at"],
        )

    @staticmethod
    def _row(db: sqlite3.Connection, ref: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM skills WHERE ref=?", (ref,)).fetchone()
        if not isinstance(row, sqlite3.Row):
            raise SkillMissing("skill version not installed")
        return row

    def inspect(self, ref: str) -> SkillInfo:
        self.permissions.require(Permission.KERNEL_READ, resource(ref), actor="skill-inspect")
        with self._transaction() as db:
            return self._info(self._row(db, ref))

    def catalog_refs(self) -> list[str]:
        """Only verified, visible, non-revoked versions. No action audit or dispatch."""
        with self._transaction() as db:
            refs = []
            for row in db.execute("SELECT * FROM skills WHERE revoked_at IS NULL ORDER BY ref"):
                try:
                    ref = self._verified(row).manifest.ref
                except SkillError:
                    continue
                decision = self.permissions.check(
                    Permission.KERNEL_READ, resource(ref), "tool-status", audit=False
                )
                if decision.allowed:
                    refs.append(ref)
            return refs

    def revoke(self, ref: str) -> str:
        target = resource(ref)
        with self._transaction(write=True) as db:
            self.permissions.require(Permission.SKILL_REVOKE, target, actor="skill-revoke")
            row = self._row(db, ref)
            if row["revoked_at"] is not None:
                return str(row["revoked_at"])
            now = datetime.now(UTC).isoformat()
            db.execute("UPDATE skills SET revoked_at=? WHERE ref=?", (now, ref))
            return now

    def invoke(self, ref: str, request_id: str, text: str) -> Receipt:
        target = resource(ref)
        check_request_id(request_id)
        if len(text) > MAX_TEXT_BYTES:
            raise SkillError("input byte limit exceeded")
        try:
            data = text.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise SkillError("input must be valid UTF-8") from exc
        with self._transaction(write=True) as db:
            # Serialize with revoke and competing retries. Re-evaluate authority even on replay.
            self.permissions.require(Permission.SKILL_INVOKE, target, actor="skill-invoke")
            info = self._info(self._row(db, ref))
            if info.revoked_at is not None:
                raise SkillConflict("skill version revoked")
            if len(data) > info.manifest.max_input_bytes:
                raise SkillError("input byte limit exceeded")
            input_hash = hashlib.sha256(data).hexdigest()
            prior = db.execute(
                "SELECT * FROM receipts WHERE request_id=?", (request_id,)
            ).fetchone()
            if prior:
                receipt = Receipt.model_validate(dict(prior))
                if (receipt.ref, receipt.manifest_sha256, receipt.input_sha256) != (
                    ref,
                    info.digest,
                    input_hash,
                ):
                    raise SkillConflict("request id already bound to another invocation")
                return receipt

            # The v1 schema admits exactly citation.count. No dynamic dispatch or plugins.
            receipt = Receipt(
                request_id=request_id,
                ref=ref,
                manifest_sha256=info.digest,
                input_sha256=input_hash,
                input_bytes=len(data),
                citation_count=sum(1 for _ in _CITATION.finditer(text)),
                completed_at=datetime.now(UTC).isoformat(),
            )
            db.execute(
                """INSERT INTO receipts VALUES(
                :request_id,:ref,:manifest_sha256,:input_sha256,:input_bytes,
                :citation_count,:completed_at)""",
                receipt.model_dump(),
            )
            return receipt

    def receipt(self, request_id: str) -> Receipt:
        check_request_id(request_id)
        with self._transaction() as db:
            row = db.execute("SELECT * FROM receipts WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                raise SkillMissing("receipt not found")
            self.permissions.require(Permission.KERNEL_READ, resource(row["ref"]), "skill-receipt")
            return Receipt.model_validate(dict(row))
