"""Rollback and branch materialization share one admission + projection protocol."""

import asyncio
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gaia.continuity.codec import canonical_json, sha256_text
from gaia.continuity.errors import ContinuityIntegrityError
from gaia.continuity.records import Checkpoint
from gaia.continuity.schema import SCHEMA_VERSION
from gaia.continuity.store import ContinuityStore
from gaia.core.runtime import GaiaRuntime, create_runtime
from gaia.core.session import Session
from gaia.kernel.resource_budget import ResourceBudget
from gaia.security.permission_manager import Permission
from gaia.security.policy import SecurityDecision, SecurityPolicy
from gaia.server.app import create_app
from tests.integration.test_serve_memory_restart import _serve

API = "/kernel/continuity"


def _runtime(tmp: Path, durable: bool = True) -> GaiaRuntime:
    return create_runtime(
        kernel_db_path=tmp / "kernel" if durable else ":memory:",
        continuity_path=tmp / "journal",
        grant_local_kernel_admin=True,
    )


class _Wait(SecurityPolicy):
    def evaluate_objective(self, objective: str) -> SecurityDecision:
        return SecurityDecision(allowed=True, requires_human_approval=True)


@pytest.mark.parametrize("branch", [False, True])
@pytest.mark.parametrize("durable", [False, True])
def test_restore_never_rewinds_authority_or_balances(
    tmp_path: Path, durable: bool, branch: bool
) -> None:
    runtime = _runtime(tmp_path, durable)
    kernel = runtime.kernel
    journal = kernel.continuity
    assert journal
    kernel.policy.security_policy = _Wait()
    goal = asyncio.run(kernel.run("A local note", "s", ["file.read"])).goal
    source = journal.store.list_checkpoints()[-1]
    kernel.grant_approval(goal.id, "human")
    task = journal.store.get_task_by_goal(goal.id)
    assert task and journal.approval_is_live(task.task_id, task.action_fingerprint)
    # All three current copies have independently more conservative evidence
    # than the checkpoint. A restore must not pick just the historical copy.
    kernel._budgets[goal.id].snapshot.steps_used = 4
    budget = kernel.store.get_budget(goal.id)
    assert budget
    budget["memory_writes_used"] = 6
    kernel.store.save_budget(goal.id, budget)
    task.budget["budget"]["max_steps"] = 5
    journal.store.update_task_budget(goal.id, task.budget)
    later = asyncio.run(kernel.run("Later work", "s")).goal
    kernel.interrupts.request(later.id, "absent after rollback")
    kernel.interrupts.request_global("operator hold")
    head = journal.store.list_checkpoints()[-1].checkpoint_id
    client = TestClient(create_app(runtime))
    if branch:
        fork = journal.store.create_branch(source.checkpoint_id, "alternative", {}, {})
        url, data = f"{API}/branches/{fork.branch_id}/materialize?expected_head_id={head}", {}
    else:
        url, data = (
            f"{API}/rollback",
            {"checkpoint_id": source.checkpoint_id, "expected_head_id": head},
        )
    runtime.permission_manager.deny(Permission.KERNEL_ADMIN, source.checkpoint_id)
    assert client.post(url, json=data).status_code == 403
    assert journal.approval_is_live(task.task_id, task.action_fingerprint)
    assert journal.store.list_checkpoints()[-1].checkpoint_id == head
    runtime.permission_manager.grant(
        Permission.KERNEL_ADMIN, source.checkpoint_id, human_approved=True
    )
    result = client.post(url, json=data).raise_for_status().json()["checkpoint"]
    assert client.post(url, json=data).raise_for_status().json()["checkpoint"] == result
    assert journal.store.verify_chain()
    assert kernel.interrupts.pending_count() == 1 and kernel.interrupts.is_interrupted(goal.id)
    assert kernel.store.get_goal(later.id) is None and kernel.store.get_budget(later.id) is None
    assert not journal.approval_is_live(task.task_id, task.action_fingerprint)
    assert all(a.expired for a in journal.store.list_approval_events())
    merged = kernel.get_budget(goal.id)
    assert merged and merged["steps_used"] == 4 and merged["memory_writes_used"] == 6
    assert merged["budget"]["max_steps"] == 5
    assert kernel.store.get_budget(goal.id) == merged
    assert journal.store.get_task_by_goal(goal.id).budget == merged
    fresh = _runtime(tmp_path, durable)
    assert fresh.kernel.goals.get(later.id) is None
    assert fresh.kernel.get_budget(goal.id) == merged
    client = TestClient(create_app(fresh))
    resume = f"/kernel/goals/{goal.id}/resume"
    fresh.permission_manager.deny(Permission.FILE_READ)
    assert "stale permission" in client.post(resume).json()["detail"]
    fresh.permission_manager.grant(Permission.FILE_READ)
    assert "no live in-process approval" in client.post(resume).json()["detail"]
    fresh.kernel.grant_approval(goal.id, "human again")
    assert client.post(url, json=data).raise_for_status().json()["checkpoint"] == result
    assert client.post(resume).raise_for_status().json()["result"]["goal"]["status"] == "completed"
    assert client.post(url, json=data).status_code == 409  # no reopening the completed goal


def test_journal_commit_is_atomic_and_failed_projection_recovers(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    kernel = runtime.kernel
    kernel.interrupts.request_global("pause")
    kept = asyncio.run(kernel.run("First", "s")).goal.id
    journal = kernel.continuity
    assert journal
    checkpoint = journal.store.list_checkpoints()[-1].checkpoint_id
    removed = asyncio.run(kernel.run("Second", "s")).goal.id
    head = journal.store.list_checkpoints()[-1].checkpoint_id
    with sqlite3.connect(tmp_path / "journal") as db:
        db.execute("""CREATE TRIGGER storage_failure BEFORE INSERT ON checkpoints
                      BEGIN SELECT RAISE(FAIL,'journal write failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="journal write"):
        runtime.rollback_checkpoint(checkpoint)
    assert journal.store.get_goal(removed) and kernel.store.get_goal(removed)
    assert journal.store.pending_projection() is None
    with sqlite3.connect(tmp_path / "journal") as db:
        db.execute("DROP TRIGGER storage_failure")
    with sqlite3.connect(tmp_path / "kernel") as db:
        db.execute("""CREATE TRIGGER storage_failure BEFORE DELETE ON goals
                      BEGIN SELECT RAISE(FAIL,'mirror write failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="mirror write"):
        runtime.rollback_checkpoint(checkpoint, expected_head_id=head)
    pending = journal.store.pending_projection()
    assert pending and not journal.store.get_goal(removed) and kernel.store.get_goal(removed)
    with pytest.raises(RuntimeError, match="projection incomplete"):
        asyncio.run(kernel.resume(kept))
    with pytest.raises(ContinuityIntegrityError, match="another kernel store"):
        create_runtime(continuity_path=tmp_path / "journal", kernel_db_path=tmp_path / "other")
    with sqlite3.connect(tmp_path / "kernel") as db:
        db.execute("DROP TRIGGER storage_failure")
    fresh = _runtime(tmp_path)
    assert fresh.kernel.goals.get(kept) and fresh.kernel.store.get_goal(kept)
    assert fresh.kernel.goals.get(removed) is None and fresh.kernel.store.get_goal(removed) is None
    assert journal.store.pending_projection() is None
    assert fresh.rollback_checkpoint(checkpoint, expected_head_id=head).checkpoint_id == pending


def test_stale_session_deletion_and_terminal_decisions_refused(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    journal = runtime.kernel.continuity
    assert journal
    original = Session(id="session", workspace_id="old")
    runtime.persist_session(original)
    runtime.kernel.policy.security_policy = _Wait()
    goal = asyncio.run(runtime.kernel.run("Wait", original.id)).goal.id
    source = journal.store.list_checkpoints()[-1].checkpoint_id
    runtime.persist_session(original.model_copy(update={"workspace_id": "new"}))
    with pytest.raises(ContinuityIntegrityError, match="session identity"):
        runtime.rollback_checkpoint(source)
    runtime.persist_session(original)
    runtime.kernel.deny_approval(goal, "ada", "not now")
    with pytest.raises(ContinuityIntegrityError, match="terminal"):
        runtime.rollback_checkpoint(source)
    runtime.kernel.delete_goal(goal)
    with pytest.raises(ContinuityIntegrityError, match="resurrect"):
        runtime.rollback_checkpoint(source)
    assert not journal.store.get_goal(goal)


def test_journal_only_witness_failure_does_not_restore_approval(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    runtime.kernel.policy.security_policy = _Wait()
    goal = asyncio.run(runtime.kernel.run("Wait", "s")).goal
    journal = runtime.kernel.continuity
    assert journal
    source = journal.store.list_checkpoints()[-1].checkpoint_id
    event = journal.grant(goal, "human")
    assert journal.approval_is_live(event.task_id, event.action_fingerprint)

    def fail(_: Checkpoint) -> None:
        raise OSError("secondary witness unavailable")

    journal.store.checkpoint_witness = fail
    with pytest.raises(OSError):
        journal.rollback(source, kernel_id="direct journal caller")
    assert not journal.approval_is_live(event.task_id, event.action_fingerprint)


@pytest.mark.parametrize("changed", ["neither", "kernel", "journal"])
def test_lost_ack_replays_only_the_same_projection(
    tmp_path: Path, changed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime(tmp_path)
    kernel = runtime.kernel
    journal = kernel.continuity
    assert journal
    first = asyncio.run(kernel.run("One", "s")).goal.id
    source = journal.store.list_checkpoints()[-1].checkpoint_id
    later = asyncio.run(kernel.run("Two", "s")).goal.id
    client = TestClient(create_app(runtime))

    def fail(_: str) -> None:
        raise OSError("lost journal acknowledgement")

    with monkeypatch.context() as patch:
        patch.setattr(journal.store, "acknowledge_projection", fail)
        with pytest.raises(OSError):
            runtime.rollback_checkpoint(source)
    assert journal.store.pending_projection() and not kernel.store.get_goal(later)
    if changed == "kernel":
        saved = kernel.store.get_budget(first)
        assert saved
        saved["steps_used"] += 1
        kernel.store.save_budget(first, saved)
    if changed == "journal":
        journal.store.ensure_session("unexpected-change")
    response = client.get("/kernel/goals")
    if changed == "neither":
        assert response.status_code == 200 and not journal.store.pending_projection()
    else:
        assert response.status_code == 503 and journal.store.pending_projection()
        assert client.get("/health").status_code == 200
        if changed == "kernel":
            assert kernel.store.get_budget(first) == saved


def test_an_unrelated_publication_cannot_rebind_an_interrupted_task(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    journal = runtime.kernel.continuity
    assert journal
    runtime.kernel.interrupts.request_global("pause")
    goal = asyncio.run(runtime.kernel.run("A", "s")).goal.id

    def select(model: str) -> None:
        runtime.model_catalog.enabled_providers()[0].name = model
        journal.model_id = model
        journal.model_configuration = runtime.model_catalog.model_dump(mode="json")

    select("a-unrelated-model")
    later = asyncio.run(runtime.kernel.run("B", "s")).goal.id
    source = journal.store.list_checkpoints()[-1].checkpoint_id
    with pytest.raises(ContinuityIntegrityError, match="does not switch models"):
        asyncio.run(runtime.kernel.resume(goal))
    with pytest.raises(ContinuityIntegrityError, match="task model binding"):
        runtime.rollback_checkpoint(source)
    select("a-third-model")
    with pytest.raises(ContinuityIntegrityError, match="task model binding"):
        journal.migrate_model(source, kernel_id="third")
    select("a-unrelated-model")
    assert asyncio.run(runtime.kernel.resume(later)).goal.status == "completed"


@pytest.mark.parametrize(
    ("version", "body_version", "ok"),
    [
        (1, 1, True),
        (2, 2, True),
        (3, 3, True),
        (4, 4, True),
        (1, 2, False),
        (99, 99, False),
    ],
)
def test_restore_checks_historical_revision_and_leaves_source_untouched(
    tmp_path: Path, version: int, body_version: int, ok: bool
) -> None:
    store = ContinuityStore(tmp_path / "journal")
    cp = store.publish_checkpoint(reason="legacy", kernel_id="old")
    body = json.loads(cp.payload_json or "")
    body["schema_version"] = body_version
    if body_version == 1:
        del body["sessions"]
    raw = canonical_json(body)
    with sqlite3.connect(store.db_path) as db:
        db.execute(
            "UPDATE checkpoints SET schema_version=?,payload_json=?,payload_sha256=?",
            (version, raw, sha256_text(raw)),
        )
    if ok:
        result = store.rollback_to(cp.checkpoint_id)
        assert result.schema_version == SCHEMA_VERSION
        assert json.loads(result.payload_json or "")["restore"]["source_version"] == version
    else:
        with pytest.raises(ContinuityIntegrityError, match="revision"):
            store.rollback_to(cp.checkpoint_id)
        assert len(store.list_checkpoints()) == 1
    assert store.verify_chain()
    assert store.get_checkpoint(cp.checkpoint_id).payload_json == raw


def test_real_serve_model_migration_and_rollback_after_restart(tmp_path: Path) -> None:
    directory = tmp_path / ".gaia"
    journal_path = directory / "continuity.sqlite3"
    seed = create_runtime(kernel_db_path=directory / "kernel.sqlite3", continuity_path=journal_path)
    journal = seed.kernel.continuity
    assert journal
    journal.model_id = "previous-model"
    seed.kernel.interrupts.request_global("pause")
    goal = asyncio.run(seed.kernel.run("Before restart", "s", budget=ResourceBudget(max_steps=4)))
    source = journal.store.list_checkpoints()[-1].checkpoint_id
    # Seed in this test process: release its PID lock before opening the real server.
    journal.store.lock_path.unlink()
    with _serve(tmp_path) as first:
        resume = f"/kernel/goals/{goal.goal.id}/resume"
        assert first.post(resume).status_code == 409
        path, data = f"{API}/model-migrations", {"from_checkpoint_id": source}
        migration = first.post(path, json=data).raise_for_status().json()
        assert not migration["executes_task"] and not migration["grants_approval"]
        assert first.post(path, json=data).raise_for_status().json() == migration
        checkpoint = migration["migration"]["to_checkpoint_id"]
        later = first.post("/kernel/tasks", json={"task": "After migration"}).json()["result"]
        head = first.get(API).json()["published_head"]
        rollback = {"checkpoint_id": checkpoint, "expected_head_id": head}
        receipt = first.post(f"{API}/rollback", json=rollback).raise_for_status().json()
    with _serve(tmp_path) as second:
        assert second.post(f"{API}/rollback", json=rollback).raise_for_status().json() == receipt
        assert second.get(f"/kernel/goals/{later['goal']['id']}").status_code == 404
        assert (
            second.post(resume).raise_for_status().json()["result"]["goal"]["status"] == "completed"
        )
        assert second.get(f"{API}/checkpoints").json()["integrity_ok"]
    inspected = subprocess.run(
        ["gaia", "continuity", "--db", str(journal_path)],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "available" in inspected.stdout and "model_migration_count" in inspected.stdout
