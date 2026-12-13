"""Compatibility and refusal conditions for explicit model-observation migration."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gaia.continuity.codec import canonical_json, sha256_text
from gaia.continuity.errors import ContinuityIntegrityError
from gaia.continuity.journal import ContinuityJournal
from gaia.continuity.records import Checkpoint
from gaia.continuity.schema import SCHEMA_VERSION
from gaia.continuity.store import ContinuityStore
from gaia.continuity.task_state import TaskState
from gaia.core.runtime import create_runtime
from gaia.kernel.goal_manager import Goal, GoalStatus
from gaia.security.field_cipher import FieldCipher, is_sealed
from gaia.security.permission_manager import Permission
from gaia.security.policy import SecurityDecision, SecurityPolicy
from gaia.server.app import create_app


def _journal(tmp_path: Path, repo: Path | None = None) -> ContinuityJournal:
    return ContinuityJournal(
        ContinuityStore(tmp_path / "journal.db"),
        model_id="first",
        repository_root=repo,
        tool_policy={"sandbox": True},
    )


def _source(journal: ContinuityJournal) -> Checkpoint:
    checkpoint = journal.publish(reason="original", kernel_id="old")
    journal.model_id = "current"
    return checkpoint


def _v3(journal: ContinuityJournal) -> Checkpoint:
    """Make the original v3 disk format, including its unchanged checkpoint body."""
    checkpoint = _source(journal)
    body = json.loads(checkpoint.payload_json or "")
    body["schema_version"] = 3
    raw = canonical_json(body)
    assert journal.store.rollback_schema(3, force=True) == 3
    with sqlite3.connect(journal.store.db_path) as db:
        db.execute(
            "UPDATE checkpoints SET schema_version=3,payload_json=?,payload_sha256=?",
            (raw, sha256_text(raw)),
        )
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone() == (3,)
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='model_migrations'"
        ).fetchall()
    journal.store = ContinuityStore(journal.store.db_path)
    assert journal.store.schema_version() == SCHEMA_VERSION
    upgraded = journal.store.get_checkpoint(checkpoint.checkpoint_id)
    assert upgraded is not None and upgraded.payload_json == raw
    return upgraded


def test_v3_parent_mixed_revision_history_and_concurrent_retry(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    parent = _v3(journal)
    # A non-environment checkpoint does not replace the observation; the
    # logical parent and the previous chronological digest are distinct.
    intervening = journal.store.publish_checkpoint(reason="post_recovery", kernel_id="recovery")
    assert intervening.payload_sha256 != parent.payload_sha256
    before = journal.store.get_checkpoint(parent.checkpoint_id)
    witnessed: list[str] = []
    journal.store.checkpoint_witness = lambda cp: witnessed.append(cp.checkpoint_id)
    with ThreadPoolExecutor(max_workers=2) as threads:
        records = list(
            threads.map(
                lambda _: journal.migrate_model(parent.checkpoint_id, kernel_id="new"), range(2)
            )
        )
    item = records[0]
    assert records == [item, item]
    assert item.automatic is False and item.executes_task is False
    assert (item.from_model_id, item.to_model_id) == ("first", "current")
    child = journal.store.get_checkpoint(item.to_checkpoint_id)
    assert child and child.parent_checkpoint_id == parent.checkpoint_id
    assert child.previous_hash == intervening.payload_sha256
    assert json.loads(child.payload_json or "")["model_migration"] == {
        **item.model_dump(mode="json"),
        "from_checkpoint_sha256": parent.payload_sha256,
    }
    assert witnessed == [child.checkpoint_id]
    assert journal.store.get_checkpoint(parent.checkpoint_id) == before
    assert journal.store.verify_chain()
    assert journal.store.list_model_migrations() == [item]
    assert journal.status_summary()["model_migration_count"] == 1
    assert journal.store.export_audit_bundle()["model_migrations"] == [item.model_dump(mode="json")]
    assert len([e for e in journal.recent_events() if e.name == "model_migrated"]) == 1
    reopened = _journal(tmp_path)
    reopened.model_id = journal.model_id
    assert reopened.migrate_model(parent.checkpoint_id, kernel_id="restart") == item
    reopened.model_id = "third"
    with pytest.raises(ContinuityIntegrityError, match="not the latest"):
        reopened.migrate_model(parent.checkpoint_id, kernel_id="restart")


def _historical_v4(journal: ContinuityJournal, parent: Checkpoint) -> Checkpoint:
    # Build the v4 automatic record exactly as acaf5a8 stored it. Its reason
    # and created_at were side-index only; it had no from_checkpoint_sha256.
    child = journal.publish(reason="model_migration", kernel_id="legacy")
    payload = json.loads(child.payload_json or "")
    digest = payload["process"]["model_configuration_sha256"]
    legacy = {
        "migration_id": "legacy",
        "from_checkpoint_id": parent.checkpoint_id,
        "to_checkpoint_id": child.checkpoint_id,
        "from_model_id": "first",
        "to_model_id": "current",
        "from_model_configuration_sha256": digest,
        "to_model_configuration_sha256": digest,
        "automatic": True,
        "executes_task": False,
    }
    payload["model_migration"] = legacy
    payload["schema_version"] = 4
    raw = canonical_json(payload)
    path = journal.store.db_path
    reason = "resume continued under the current model"
    assert journal.store.rollback_schema(4, force=True) == 4
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE checkpoints SET schema_version=4,payload_json=?,payload_sha256=? "
            "WHERE checkpoint_id=?",
            (raw, sha256_text(raw), child.checkpoint_id),
        )
        db.execute(
            "INSERT INTO model_migrations VALUES (:migration_id,:from_checkpoint_id,"
            ":to_checkpoint_id,:from_model_id,:to_model_id,:from_model_configuration_sha256,"
            ":to_model_configuration_sha256,:reason,:automatic,:executes_task,:created_at)",
            {**legacy, "reason": reason, "created_at": child.created_at.isoformat()},
        )
    journal.store = ContinuityStore(path, cipher=FieldCipher(b"x" * 32))
    return child


def test_historical_v4_record_is_read_without_reinterpreting_it(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    parent = _v3(journal)
    child = _historical_v4(journal, parent)
    store = journal.store
    path = store.db_path
    assert store.verify_chain()
    (recorded,) = store.list_model_migrations()
    assert recorded.automatic and not recorded.executes_task
    assert recorded.reason == "resume continued under the current model"
    with sqlite3.connect(path) as db:
        assert is_sealed(db.execute("SELECT reason FROM model_migrations").fetchone()[0])
        assert db.execute("SELECT name FROM schema_migrations WHERE version=4").fetchone() == (
            "model_migration",
        )
    with pytest.raises(ContinuityIntegrityError, match="not the latest"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="now")
    journal.model_configuration = {"revision": 2}  # configuration drift alone
    added = journal.migrate_model(child.checkpoint_id, kernel_id="now")
    assert added.from_model_id == added.to_model_id == "current"
    assert added.from_model_configuration_sha256 != added.to_model_configuration_sha256
    assert store.list_model_migrations() == [recorded, added]
    assert store.verify_chain() and store.verify_checkpoint(child.checkpoint_id)
    with pytest.raises(ContinuityIntegrityError, match="force"):
        store.rollback_schema(3)
    assert store.rollback_schema(3, force=True) == 3
    with sqlite3.connect(path) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='model_migrations'"
        ).fetchall()
    assert store.migrate() == SCHEMA_VERSION and store.list_model_migrations() == []
    assert store.verify_chain()


def test_historical_automatic_row_cannot_rebind_interrupted_work(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    goal = Goal(objective="Review note", session_id="s", status=GoalStatus.INTERRUPTED)
    journal.record(goal, TaskState.INTERRUPTED, "interrupted")
    parent = _v3(journal)
    _historical_v4(journal, parent)
    assert journal.store.list_model_migrations()[0].automatic
    with pytest.raises(ContinuityIntegrityError):
        journal.assert_resume_current(goal.id)
    confirmed = journal.migrate_model(parent.checkpoint_id, kernel_id="current")
    assert not confirmed.automatic
    assert journal.migrate_model(parent.checkpoint_id, kernel_id="current") == confirmed
    journal.assert_resume_current(goal.id)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM process_snapshots",
        "DELETE FROM repository_snapshots",
        "UPDATE process_snapshots SET tool_policy_sha256='different'",
        "UPDATE process_snapshots SET switches_model=1",
        "UPDATE repository_snapshots SET modifies_worktree=1",
        "UPDATE repository_snapshots SET changed_paths_json='null'",
        "UPDATE repository_snapshots SET note='different'",
        "UPDATE checkpoints SET previous_hash='broken'",
        "UPDATE checkpoints SET payload_json='{}'",
    ],
)
def test_invalid_chain_or_source_index_cannot_publish(tmp_path: Path, sql: str) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    with sqlite3.connect(journal.store.db_path) as db:
        db.execute(sql)
    with pytest.raises(ContinuityIntegrityError):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert len(journal.store.list_checkpoints()) == 1
    assert journal.store.list_model_migrations() == []


@pytest.mark.parametrize("section", ["process", "repository"])
def test_missing_payload_observation_is_not_an_environment_match(
    tmp_path: Path, section: str
) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    payload = json.loads(parent.payload_json or "")
    del payload[section]
    raw = canonical_json(payload)
    with sqlite3.connect(journal.store.db_path) as db:
        db.execute(
            "UPDATE checkpoints SET payload_json=?,payload_sha256=?", (raw, sha256_text(raw))
        )
    assert journal.store.verify_chain()
    with pytest.raises(ContinuityIntegrityError, match="index"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert not journal.store.list_model_migrations()


def test_pending_restore_projection_blocks_migration(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    with sqlite3.connect(journal.store.db_path) as db:
        db.execute(
            "INSERT INTO restore_projection VALUES (1, ?, 'pending')", (parent.checkpoint_id,)
        )
    with pytest.raises(ContinuityIntegrityError, match="restore projection"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert not journal.store.list_model_migrations()


def test_retries_recheck_live_state_and_audit_index(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    with sqlite3.connect(journal.store.db_path) as db:
        db.execute("UPDATE model_migrations SET reason='rewritten'")
    with pytest.raises(ContinuityIntegrityError, match="index"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    journal.store.ensure_session("unpublished")
    with pytest.raises(ContinuityIntegrityError, match="live journal state"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert len(journal.store.list_checkpoints()) == 2


@pytest.mark.parametrize("new_checkpoint", [None, "no_environment", "environment"])
def test_migration_cannot_bless_unrelated_work(tmp_path: Path, new_checkpoint: str | None) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    journal.store.upsert_goal(Goal(objective="Different", session_id="unrelated"))
    if new_checkpoint == "environment":
        journal.publish(reason="later", kernel_id="other")
    elif new_checkpoint:
        journal.store.publish_checkpoint(reason="later", kernel_id="other")
    with pytest.raises(ContinuityIntegrityError, match="live journal state"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert journal.store.list_model_migrations() == []


def test_only_latest_environment_can_be_source(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    current = journal.publish(reason="more recent", kernel_id="other")
    with pytest.raises(ContinuityIntegrityError, match="not the latest"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    with pytest.raises(ContinuityIntegrityError, match="not changed"):
        journal.migrate_model(current.checkpoint_id, kernel_id="new")
    assert not journal.store.list_model_migrations()


def test_drift_requires_complete_model_policy_and_repository_observations(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    journal.tool_policy = {"sandbox": False}
    comparison = journal.environment_report()["comparison"]
    assert comparison["model_switched"] and comparison["tool_policy_changed"]
    with pytest.raises(ContinuityIntegrityError, match="tool policy"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    journal.tool_policy = {"sandbox": True}
    journal.model_id = ""
    with pytest.raises(ContinuityIntegrityError, match="model or policy observation"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    journal.model_id = "current"
    journal.repository_root = tmp_path / "missing"
    with pytest.raises(ContinuityIntegrityError, match="repository"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    unavailable = _source(journal)
    with pytest.raises(ContinuityIntegrityError, match="could not be observed"):
        journal.migrate_model(unavailable.checkpoint_id, kernel_id="new")
    assert journal.store.list_model_migrations() == []


def test_dirty_path_digest_does_not_certify_file_contents(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in [
        ["init"],
        [
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@example.org",
            "commit",
            "--allow-empty",
            "-m",
            "baseline",
        ],
    ]:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    journal = _journal(tmp_path, repo)
    clean = _source(journal)
    untracked = repo / "note"
    untracked.write_text("first")
    with pytest.raises(ContinuityIntegrityError, match="repository"):
        journal.migrate_model(clean.checkpoint_id, kernel_id="new")
    dirty = journal.publish(reason="dirty", kernel_id="new")
    untracked.write_text("second")
    journal.model_id = "third"
    with pytest.raises(ContinuityIntegrityError, match="clean observed"):
        journal.migrate_model(dirty.checkpoint_id, kernel_id="new")
    untracked.unlink()
    new_clean = journal.publish(reason="clean", kernel_id="new")
    journal.model_id = "fourth"
    assert journal.migrate_model(new_clean.checkpoint_id, kernel_id="new").to_model_id == "fourth"


def test_active_journal_work_is_not_migratable(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    goal = journal.store.upsert_goal(Goal(objective="Starting", session_id="s"))
    journal.store.transition_task(goal, TaskState.CREATED, "starting")
    parent = _source(journal)
    with pytest.raises(ContinuityIntegrityError, match="active"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert not journal.store.list_model_migrations()


def test_migration_publication_and_index_are_atomic(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    parent = _source(journal)
    with sqlite3.connect(journal.store.db_path) as db:
        db.execute(
            "CREATE TRIGGER broken BEFORE INSERT ON model_migrations "
            "BEGIN SELECT RAISE(FAIL,'unavailable'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="unavailable"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert journal.store.verify_chain()
    assert [c.checkpoint_id for c in journal.store.list_checkpoints()] == [parent.checkpoint_id]
    assert len(journal.store.list_repository_snapshots()) == 1
    assert len(journal.store.list_process_snapshots()) == 1


def test_witness_failure_after_commit_cannot_preserve_a_stale_grant(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    goal = Goal(objective="Review note", session_id="s", status=GoalStatus.WAITING_FOR_USER)
    task = journal.record(goal, TaskState.WAITING_FOR_USER, "waiting")
    parent = _source(journal)
    journal.grant(goal, "before")

    def broken(_: Checkpoint) -> None:
        raise OSError("secondary witness unavailable")

    journal.store.checkpoint_witness = broken
    with pytest.raises(OSError, match="secondary witness unavailable"):
        journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert journal.store.list_approval_events()[0].expired
    assert not journal.approval_is_live(task.task_id, task.action_fingerprint)
    journal.grant(goal, "after")
    replay = journal.migrate_model(parent.checkpoint_id, kernel_id="new")
    assert journal.store.list_model_migrations() == [replay]
    assert journal.approval_is_live(task.task_id, task.action_fingerprint)


class _RequiresApproval(SecurityPolicy):
    def evaluate_objective(self, objective: str) -> SecurityDecision:
        return SecurityDecision(allowed=True, requires_human_approval=True)


def test_operator_endpoint_and_resume_have_separate_admission(tmp_path: Path) -> None:
    runtime = create_runtime(continuity_path=tmp_path / "j.db", grant_local_kernel_admin=False)
    kernel = runtime.kernel
    journal = kernel.continuity
    assert journal is not None
    kernel.policy.security_policy = _RequiresApproval()
    current_model = journal.model_id
    journal.model_id = "archived"
    client = TestClient(create_app(runtime))
    waiting = client.post("/kernel/tasks", json={"task": "Draft a local note"}).json()["result"]
    goal_id = waiting["goal"]["id"]
    assert waiting["goal"]["status"] == GoalStatus.WAITING_FOR_USER
    source = journal.store.list_checkpoints()[-1].checkpoint_id
    journal.model_id = current_model
    resume = f"/kernel/goals/{goal_id}/resume"
    assert "does not switch models" in client.post(resume).json()["detail"]
    path = "/kernel/continuity/model-migrations"
    body = {"from_checkpoint_id": source}
    assert client.post(path, json=body).status_code == 403
    runtime.permission_manager.grant(Permission.KERNEL_ADMIN, source, human_approved=True)
    assert client.post(path, json={**body, "to_model_id": "operator-picked"}).status_code == 422
    kernel._running.add("another")
    assert client.post(path, json=body).status_code == 409
    assert client.get(path).json()["count"] == 0
    kernel._running.remove("another")
    kernel.policy.security_policy.sandbox_required = False
    assert "current runtime configuration" in client.post(path, json=body).json()["detail"]
    kernel.policy.security_policy.sandbox_required = True
    before_budget = kernel.store.get_budget(goal_id)
    assert before_budget
    kernel.store.save_budget(goal_id, {**before_budget, "steps_used": 20})
    assert "budgets disagree" in client.post(path, json=body).json()["detail"]
    assert not journal.store.list_model_migrations()
    kernel.store.save_budget(goal_id, before_budget)
    before = journal.store.list_transitions()
    result = client.post(path, json=body)
    assert result.status_code == 200, result.text
    assert not any(result.json()[k] for k in ("switches_model", "executes_task", "grants_approval"))
    assert client.post(path, json=body).json() == result.json()
    assert client.get(path).json()["migrations"] == [result.json()["migration"]]
    assert "no live in-process approval" in client.post(resume).json()["detail"]
    assert kernel.goals.require(goal_id).status == GoalStatus.WAITING_FOR_USER
    assert journal.store.list_transitions() == before
    assert journal.store.list_approval_events() == []
    kernel.grant_approval(goal_id, "operator")
    resumed = client.post(resume)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["result"]["goal"]["status"] == GoalStatus.COMPLETED
    assert client.get(path).json()["count"] == 1
