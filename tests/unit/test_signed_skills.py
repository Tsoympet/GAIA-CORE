import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gaia.security.permission_manager import Permission, PermissionManager
from gaia.skills.manifest import (
    MAX_PACKAGE_BYTES,
    MAX_TEXT_BYTES,
    SkillConflict,
    SkillError,
    verify,
)
from gaia.skills.registry import SkillRegistry, resource

REF = "counter@1.2.3"


class Issuer:
    """Test-only ephemeral issuer. Nothing private is serialized."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.keys = {"test": self.key.public_key().public_bytes_raw()}

    def sign(self, **fields: object) -> bytes:
        body = {
            "schema": "gaia.skill.v1",
            "id": "counter",
            "version": "1.2.3",
            "signer": "test",
            "operation": "citation.count",
            "permission": "skill.invoke",
            "max_input_bytes": 64,
            **fields,
        }
        data = b"gaia.skill.v1\0" + json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
        return json.dumps({"manifest": body, "signature": self.key.sign(data).hex()}).encode()


@pytest.fixture
def issuer() -> Issuer:
    return Issuer()


def grants() -> PermissionManager:
    policy = PermissionManager()
    for action in (
        Permission.PACKAGE_INSTALL,
        Permission.SKILL_REVOKE,
        Permission.SKILL_INVOKE,
        Permission.KERNEL_READ,
    ):
        policy.grant(action, resource(REF), human_approved=True)
    return policy


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": "gaia.skill.v2"},
        {"version": "01.2.3"},
        {"version": "*"},
        {"id": "../counter"},
        {"id": "a*"},
        {"operation": "run"},
        {"permission": "network.access"},
        {"file": "x"},
        {"public_key": "untrusted"},
        {"max_input_bytes": False},
        {"max_input_bytes": 0},
        {"max_input_bytes": MAX_TEXT_BYTES + 1},
        {"max_input_bytes": "64"},
        {"max_input_bytes": 1.0},
    ],
)
def test_even_valid_signatures_cannot_extend_schema(
    issuer: Issuer, changes: dict[str, Any]
) -> None:
    with pytest.raises(SkillError, match="unsupported or malformed"):
        verify(issuer.sign(**changes), issuer.keys)


def test_untrusted_or_changed_envelope(issuer: Issuer) -> None:
    raw = issuer.sign()
    with pytest.raises(SkillError, match="unknown signer"):
        verify(raw)
    with pytest.raises(SkillError, match="signature"):
        verify(raw, Issuer().keys)
    with pytest.raises(SkillError, match="signature"):
        verify(raw.replace(b'"counter"', b'"altered"'), issuer.keys)
    for bad in (
        b"\xff",
        b"[]",
        b"{",
        b"X" * (MAX_PACKAGE_BYTES + 1),
        raw.replace(b'"test"', b'"test", "signer":"test"'),
        raw.replace(b'"signature":', b'"extra":1,"signature":'),
        raw.replace(b'"signature": "', b'"signature": "!'),
    ):
        with pytest.raises(SkillError):
            verify(bad, issuer.keys)


def test_install_rejects_untrusted_packages_without_reserving_version(
    tmp_path: Path, issuer: Issuer
) -> None:
    db = SkillRegistry(tmp_path / "skills.sqlite", grants(), issuer.keys)
    for bad in (
        b"not-json",
        issuer.sign(signer="other"),
        issuer.sign().replace(b"1.2.3", b"1.2.7"),
        issuer.sign(permission="file.read"),
    ):
        with pytest.raises(SkillError):
            db.install(bad)
        assert db.catalog_refs() == []
    assert db.install(issuer.sign()).manifest.ref == REF


def test_durable_version_receipt_and_tombstone(tmp_path: Path, issuer: Issuer) -> None:
    path = tmp_path / "skills.sqlite"
    db = SkillRegistry(path, grants(), issuer.keys)
    raw = issuer.sign()
    installed = db.install(raw)
    assert db.install(json.dumps(json.loads(raw), indent=2).encode()) == installed
    with pytest.raises(SkillConflict, match="immutable"):
        db.install(issuer.sign(max_input_bytes=63))
    text = "Private summary: [1], [1], [345678]; [0], [012], [1234567]."
    got = db.invoke(REF, "a", text)
    assert got.citation_count == 3
    assert got.input_sha256 == hashlib.sha256(text.encode()).hexdigest()
    assert got.input_bytes == len(text.encode())
    assert got.manifest_sha256 == installed.digest
    assert db.inspect(REF) == installed
    restarted = SkillRegistry(path, grants(), issuer.keys)
    assert restarted.invoke(REF, "a", text) == got
    assert restarted.receipt("a") == got
    with pytest.raises(SkillConflict, match="request id"):
        restarted.invoke(REF, "a", "different")
    assert restarted.invoke(REF, "b", "é" * 32).input_bytes == 64
    for invalid in ("é" * 33, "\ud800", "A" * (MAX_TEXT_BYTES + 1)):
        with pytest.raises(SkillError):
            restarted.invoke(REF, "not-made", invalid)
    with pytest.raises(SkillError, match="invalid request id"):
        restarted.invoke(REF, "bad\n", "")
    when = restarted.revoke(REF)
    assert db.revoke(REF) == when
    for registry in (db, SkillRegistry(path, grants(), issuer.keys)):
        assert registry.inspect(REF).revoked_at == when
        assert registry.receipt("a") == got
        assert registry.catalog_refs() == []
        with pytest.raises(SkillConflict, match="revoked"):
            registry.invoke(REF, "a", text)
        with pytest.raises(SkillConflict, match="revoked"):
            registry.invoke(REF, "fresh", text)
        with pytest.raises(SkillConflict, match="revoked"):
            registry.install(raw)
    with closing(sqlite3.connect(path)) as check:
        assert check.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 2
        assert text not in "\n".join(check.iterdump())


def test_deny_by_default_and_recheck_retries(tmp_path: Path, issuer: Issuer) -> None:
    policy = PermissionManager()
    db = SkillRegistry(tmp_path / "skills.sqlite", policy, issuer.keys)
    raw = issuer.sign()
    with pytest.raises(PermissionError):
        db.install(raw)
    policy.grant(Permission.PACKAGE_INSTALL, resource(REF), human_approved=True)
    db.install(raw)
    policy.grant(Permission.SKILL_INVOKE, resource("counter@1.2.4"), human_approved=True)
    with pytest.raises(PermissionError):
        db.invoke(REF, "denied", "")
    policy.grant(Permission.SKILL_INVOKE, resource(REF))
    with pytest.raises(PermissionError):
        db.invoke(REF, "unapproved", "")
    policy.grant(Permission.SKILL_INVOKE, resource(REF), human_approved=True)
    db.invoke(REF, "ok", "")
    policy.activate_kill_switch()
    with pytest.raises(PermissionError, match="kill switch"):
        db.invoke(REF, "ok", "")
    policy.deactivate_kill_switch()
    policy.deny(Permission.SKILL_INVOKE, resource(REF))
    with pytest.raises(PermissionError):
        db.invoke(REF, "ok", "")
    with pytest.raises(PermissionError):
        db.receipt("ok")
    with pytest.raises(PermissionError):
        db.revoke(REF)
    policy.grant(Permission.SKILL_REVOKE, resource(REF))
    policy.activate_kill_switch()
    db.revoke(REF)


def test_reverify_installed_content_even_on_replay(tmp_path: Path, issuer: Issuer) -> None:
    path = tmp_path / "skills.sqlite"
    db = SkillRegistry(path, grants(), issuer.keys)
    raw = issuer.sign()
    db.install(raw)
    expected = db.invoke(REF, "one", "test")
    removed_key = SkillRegistry(path, grants(), {})
    assert removed_key.catalog_refs() == []
    with pytest.raises(SkillError, match="unknown signer"):
        removed_key.invoke(REF, "one", "test")
    assert removed_key.receipt("one") == expected

    for altered, reason in [
        ("not a blob", "stored skill envelope"),
        (raw.replace(b'"max_input_bytes": 64', b'"max_input_bytes": 99'), "signature"),
        (issuer.sign(version="2.0.0"), "identity or digest"),
        (issuer.sign(max_input_bytes=63), "identity or digest"),
    ]:
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE skills SET envelope=?", (altered,))
        assert db.catalog_refs() == []
        with pytest.raises(SkillError, match=reason):
            db.invoke(REF, "one", "test")
        with pytest.raises(SkillError, match=reason):
            db.inspect(REF)
    db.revoke(REF)  # Can still disable suspect content without trusting it.


def test_parallel_retries_and_receipt_failure(tmp_path: Path, issuer: Issuer) -> None:
    path = tmp_path / "skills.sqlite"
    db = SkillRegistry(path, grants(), issuer.keys)
    db.install(issuer.sign())
    with ThreadPoolExecutor(max_workers=8) as pool:
        runs = list(pool.map(lambda _: db.invoke(REF, "same", "[1]"), range(12)))
    assert all(r == runs[0] for r in runs)
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
        conn.execute("""CREATE TRIGGER stop BEFORE INSERT ON receipts
                        BEGIN SELECT RAISE(ABORT, 'no space'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        db.invoke(REF, "retry", "[2]")
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
        conn.execute("DROP TRIGGER stop")
    assert db.invoke(REF, "retry", "[2]").citation_count == 1


def test_versions_are_pinned_and_retries_cannot_cross_versions(
    tmp_path: Path, issuer: Issuer
) -> None:
    p = grants()
    newer = "counter@1.2.4"
    for action in (Permission.PACKAGE_INSTALL, Permission.SKILL_INVOKE):
        p.grant(action, resource(newer), human_approved=True)
    db = SkillRegistry(tmp_path / "skills.sqlite", p, issuer.keys)
    db.install(issuer.sign())
    db.install(issuer.sign(version="1.2.4"))
    db.invoke(REF, "pinned", "")
    with pytest.raises(SkillConflict, match="request id"):
        db.invoke(newer, "pinned", "")
    db.revoke(REF)
    assert db.invoke(newer, "new", "").ref == newer


def test_rejects_foreign_or_future_store(tmp_path: Path) -> None:
    path = tmp_path / "other.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE unrelated(a INTEGER)")
    with pytest.raises(SkillError, match="supported"):
        SkillRegistry(path, grants())
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("unrelated",)]
    fresh = tmp_path / "future.sqlite"
    SkillRegistry(fresh, grants())
    with closing(sqlite3.connect(fresh)) as db, db:
        db.execute("PRAGMA user_version=9")
    with pytest.raises(SkillError, match="supported"):
        SkillRegistry(fresh, grants())
