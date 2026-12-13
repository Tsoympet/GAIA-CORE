"""Both resume routes must refuse before changing live or durable execution state."""

import asyncio
import multiprocessing
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from gaia.continuity.store import ContinuityStore
from gaia.continuity.task_state import TaskState
from gaia.core.event_bus import Event, EventDomain
from gaia.core.runtime import GaiaRuntime, create_runtime
from gaia.kernel.goal_manager import Goal, GoalStatus
from gaia.kernel.resource_budget import BudgetSnapshot, ResourceBudget
from gaia.kernel.resume_gate import resume_tracker
from gaia.security.permission_manager import Permission
from gaia.security.policy import SecurityDecision, SecurityPolicy
from gaia.server.app import create_app

ROUTES = ["/kernel/goals/{}/resume", "/kernel/continuity/tasks/{}/resume"]


def _execution_state(runtime: GaiaRuntime, goal_id: str) -> tuple[object, ...]:
    kernel = runtime.kernel
    journal = kernel.continuity
    return (
        kernel.goals.require(goal_id).model_dump(),
        kernel.store.get_goal(goal_id),
        kernel.contexts.snapshot(goal_id),
        kernel.store.get_context(goal_id),
        kernel.get_budget(goal_id),
        kernel.store.get_budget(goal_id),
        kernel.events.list_events(),
        kernel.state.model_dump(),
        kernel.interrupts.pending_count(),
        [item.model_dump() for item in kernel.interrupts.history()],
        list(runtime.permission_manager.rules),
        list(runtime.memory_store.records),
        journal.store.get_task_by_goal(goal_id) if journal else None,
        journal.store.export_audit_bundle() if journal else None,
        journal.recent_events() if journal else None,
    )


@pytest.mark.parametrize("route", ROUTES)
def test_refusals_are_retryable_without_work_or_state_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    runtime = create_runtime(kernel_db_path=tmp_path / "kernel", continuity_path=tmp_path / "r2")
    client = TestClient(create_app(runtime))
    permissions = runtime.permission_manager
    permissions.grant(Permission.FILE_READ)
    runtime.kernel.interrupts.request_global("pause")
    task = (
        client.post(
            "/kernel/tasks",
            json={
                "task": "Read a note",
                "capabilities": [" FILE.READ ", "file.read", "reasoning"],
                "budget": {"max_steps": 8, "max_tool_calls": 0},
            },
        )
        .raise_for_status()
        .json()["result"]
    )
    goal_id = task["goal"]["id"]
    url = route.format(goal_id)
    runtime.kernel.interrupts.request(goal_id, "operator has not cleared this interrupt")
    run = AsyncMock(wraps=runtime.orchestrator.run)
    monkeypatch.setattr(runtime.orchestrator, "run", run)

    def refused(reason: str, **limits: int) -> None:
        before = _execution_state(runtime, goal_id)
        for _ in range(2):
            response = client.post(url, json={"budget": limits, "metadata": {"ignored": True}})
            assert response.status_code == 409
            assert reason in response.json()["detail"]
            assert _execution_state(runtime, goal_id) == before
            run.assert_not_awaited()

    permissions.deny(Permission.FILE_READ)
    refused("stale permission: file.read")
    permissions.grant(Permission.FILE_READ)
    permissions.deny(Permission.FILE_READ, "private/*")
    refused("stale permission: file.read")
    permissions.grant(Permission.FILE_READ, "private/*")
    permissions.activate_kill_switch("operator pause")
    refused("kill switch")
    permissions.deactivate_kill_switch()
    runtime.kernel.policy.security_policy.blocked_terms.append("note")
    refused("current policy")
    runtime.kernel.policy.security_policy.blocked_terms.remove("note")
    refused("resource budget: steps", max_steps=1)  # two planned nodes, neither may run
    refused("resource budget: model_calls", max_model_calls=0)
    refused("resource budget: memory_writes", max_memory_writes=1)
    refused("resource budget: wall_ms", max_wall_ms=0)

    permissions.deny(Permission.KERNEL_READ)
    before = _execution_state(runtime, goal_id)
    assert client.post(url).status_code == 403
    assert _execution_state(runtime, goal_id) == before
    run.assert_not_awaited()
    permissions.grant(Permission.KERNEL_READ)
    result = client.post(url, json={"budget": {"max_steps": 3}}).raise_for_status().json()["result"]
    assert result["goal"]["status"] == "completed"
    assert "ignored" not in result["goal"]["metadata"]
    assert result["budget"]["budget"]["max_steps"] == 3
    assert result["budget"]["budget"]["max_tool_calls"] == 0
    assert result["budget"]["steps_used"] == 2
    assert client.post(url).status_code == 409
    run.assert_awaited_once()


@pytest.mark.parametrize(
    ("snapshot", "resource", "limits"),
    [
        (BudgetSnapshot(budget=ResourceBudget(), exhausted_resource="steps"), "steps", {}),
        (
            BudgetSnapshot(budget=ResourceBudget(), tool_calls_used=2),
            "tool_calls",
            {"max_tool_calls": 1},
        ),
        (
            BudgetSnapshot(budget=ResourceBudget(), context_items_used=2),
            "context_items",
            {"max_context_items": 3},
        ),
    ],
)
def test_recorded_exhaustion_and_remaining_capacity(
    snapshot: BudgetSnapshot,
    resource: str,
    limits: dict[str, int],
) -> None:
    before = snapshot.model_dump()
    with pytest.raises(RuntimeError, match=f"resource budget: {resource}"):
        resume_tracker(
            snapshot, ResourceBudget(), ResourceBudget(**limits), nodes=1, context_items=2
        )
    assert snapshot.model_dump() == before


async def test_overlapping_retries_cannot_start_a_second_run(tmp_path: Path) -> None:
    runtime = create_runtime(continuity_path=tmp_path / "r2")
    runtime.kernel.interrupts.request_global("pause")
    goal = (await runtime.kernel.run("Summarize", "session")).goal
    seen = []

    async def retry(event: Event) -> None:
        if event.name == "goal.resume_requested":
            before = _execution_state(runtime, goal.id)
            with pytest.raises(RuntimeError, match="already resuming"):
                await runtime.kernel.resume(goal.id)
            assert _execution_state(runtime, goal.id) == before
            seen.append(event.name)

    await runtime.event_bus.subscribe(EventDomain.KERNEL, retry)
    assert (await runtime.kernel.resume(goal.id)).goal.status is GoalStatus.COMPLETED
    assert seen == ["goal.resume_requested"]
    assert len(runtime.memory_store.records) == 2  # one orchestration result and its reflection


def test_exhausted_durable_budget_cannot_be_reset_by_a_larger_request(tmp_path: Path) -> None:
    path = tmp_path / "kernel"
    runtime = create_runtime(kernel_db_path=path)

    def pause(event: Event) -> None:
        if event.name == "run.started":
            runtime.kernel.cancel_goal(event.payload["goal_id"])

    asyncio.run(runtime.event_bus.subscribe(EventDomain.KERNEL, pause))
    task = (
        TestClient(create_app(runtime))
        .post(
            "/kernel/tasks",
            json={
                "task": "Summarize",
                "budget": {"max_steps": 1},
            },
        )
        .raise_for_status()
        .json()["result"]
    )
    goal_id = task["goal"]["id"]
    assert task["interrupted"] and task["budget"]["steps_used"] == 1
    runtime.kernel.store.close()
    fresh = create_runtime(kernel_db_path=path)
    assert fresh.kernel.get_budget(goal_id) == task["budget"]
    client = TestClient(create_app(fresh))
    before = _execution_state(fresh, goal_id)
    for limits in ({}, {"max_steps": 1000}):
        response = client.post(ROUTES[0].format(goal_id), json={"budget": limits})
        assert response.status_code == 409
        assert "resource budget: steps" in response.json()["detail"]
        assert _execution_state(fresh, goal_id) == before


async def test_live_config_increase_cannot_expand_the_original_default_budget() -> None:
    runtime = create_runtime()
    runtime.kernel.default_budget.max_steps = 1
    runtime.kernel.interrupts.request_global("pause")
    task = await runtime.kernel.run("Summarize", "s", ["reasoning", "coding"])
    runtime.kernel.default_budget.max_steps = 4
    with pytest.raises(RuntimeError, match="resource budget: steps"):
        await runtime.kernel.run("other", "other", goal_id=task.goal.id, resumed=True)
    assert runtime.kernel.get_budget(task.goal.id) == task.budget


def test_legacy_interrupted_journal_without_a_ledger_does_not_get_a_refill(tmp_path: Path) -> None:
    path = tmp_path / "r2"
    store = ContinuityStore(path)
    goal = Goal(objective="Summarize", session_id="s", status=GoalStatus.INTERRUPTED)
    store.ensure_session(goal.session_id)
    store.upsert_goal(goal)
    store.transition_task(goal, TaskState.INTERRUPTED, "recovery")
    runtime = create_runtime(continuity_path=path)
    client = TestClient(create_app(runtime))
    before = _execution_state(runtime, goal.id)
    response = client.post(ROUTES[1].format(goal.id), json={"budget": {"max_steps": 16}})
    assert response.status_code == 409 and "recorded resource budget" in response.json()["detail"]
    assert _execution_state(runtime, goal.id) == before


def _crash_in_run(directory: Path, durable_kernel: bool) -> None:
    # A fresh OS process, going through the normal submit path. Exit after the
    # kernel records the first charged step but before it publishes a checkpoint.
    runtime = create_runtime(
        kernel_db_path=directory / "kernel" if durable_kernel else ":memory:",
        continuity_path=directory / "r2",
    )
    runtime.permission_manager.grant(Permission.FILE_WRITE)

    def crash(event: Event) -> None:
        if event.name == "run.started":
            os._exit(37)

    asyncio.run(runtime.event_bus.subscribe(EventDomain.KERNEL, crash))
    TestClient(create_app(runtime)).post(
        "/kernel/tasks",
        json={
            "task": "Draft note",
            "capabilities": ["file.write"],
            "budget": {"max_steps": 4},
        },
    ).raise_for_status()


@pytest.mark.parametrize(
    "durable_kernel", [True, False], ids=["kernel-and-journal", "journal-only"]
)
def test_crash_recovery_rechecks_policy_and_config_without_refilling_budget(
    tmp_path: Path, durable_kernel: bool
) -> None:
    process = multiprocessing.get_context("spawn").Process(
        target=_crash_in_run, args=(tmp_path, durable_kernel)
    )
    process.start()
    process.join(timeout=20)
    assert process.exitcode == 37
    database = tmp_path / "kernel" if durable_kernel else ":memory:"
    config = tmp_path / "kernel.yaml"
    config.write_text("kernel:\n  budgets:\n    max_steps: 1\n")
    fresh = create_runtime(tmp_path, kernel_db_path=database, continuity_path=tmp_path / "r2")
    (goal,) = fresh.kernel.goals.list_goals()
    assert goal.status is GoalStatus.INTERRUPTED
    saved = fresh.kernel.get_budget(goal.id)
    assert saved is not None and saved["steps_used"] == 1
    assert saved["budget"]["max_steps"] == 4
    client = TestClient(create_app(fresh))
    url = ROUTES[1].format(goal.id)
    before = _execution_state(fresh, goal.id)
    response = client.post(url)
    assert response.status_code == 409 and "stale permission" in response.json()["detail"]
    assert _execution_state(fresh, goal.id) == before
    fresh.permission_manager.grant(Permission.FILE_WRITE)
    before = _execution_state(fresh, goal.id)
    response = client.post(url, json={"budget": {"max_steps": 100}})
    assert response.status_code == 409 and "resource budget: steps" in response.json()["detail"]
    assert _execution_state(fresh, goal.id) == before
    fresh.kernel.store.close()

    config.write_text("kernel:\n  budgets:\n    max_steps: 3\n")
    ready = create_runtime(tmp_path, kernel_db_path=database, continuity_path=tmp_path / "r2")
    ready.permission_manager.grant(Permission.FILE_WRITE)
    result = TestClient(create_app(ready)).post(url).raise_for_status().json()["result"]
    assert result["goal"]["status"] == "completed"
    assert result["budget"]["steps_used"] == 2
    assert result["budget"]["budget"]["max_steps"] == 3
    assert result["budget"]["started_at"] == saved["started_at"]


class _RequiresApproval(SecurityPolicy):
    def evaluate_objective(self, objective: str) -> SecurityDecision:
        return SecurityDecision(allowed=True, requires_human_approval=True)


def test_live_approval_is_neither_a_permission_nor_a_restart_credential(tmp_path: Path) -> None:
    path = tmp_path / "r2"
    runtime = create_runtime(continuity_path=path)
    runtime.kernel.policy.security_policy = _RequiresApproval()
    client = TestClient(create_app(runtime))
    task = (
        client.post(
            "/kernel/tasks",
            json={
                "task": "Inspect local policy",
                "capabilities": ["shell.command"],
            },
        )
        .raise_for_status()
        .json()["result"]["goal"]
    )
    assert task["status"] == "waiting_for_user"
    goal_id = task["id"]
    approval = f"/kernel/continuity/tasks/{goal_id}/approval"
    client.post(approval, json={"decision": "approve"}).raise_for_status()
    runtime.permission_manager.grant(Permission.SHELL_COMMAND, human_approved=False)
    before = _execution_state(runtime, goal_id)
    response = client.post(ROUTES[0].format(goal_id))
    assert response.status_code == 409 and "stale permission" in response.json()["detail"]
    assert _execution_state(runtime, goal_id) == before

    fresh = create_runtime(continuity_path=path)
    fresh.kernel.policy.security_policy = _RequiresApproval()
    fresh.permission_manager.grant(Permission.SHELL_COMMAND, human_approved=True)
    client = TestClient(create_app(fresh))
    before = _execution_state(fresh, goal_id)
    with pytest.raises(RuntimeError, match="no live in-process approval"):
        asyncio.run(
            fresh.kernel.run("different objective", "other", goal_id=goal_id, from_waiting=True)
        )
    response = client.post(ROUTES[1].format(goal_id))
    assert response.status_code == 409
    assert "no live in-process approval" in response.json()["detail"]
    assert _execution_state(fresh, goal_id) == before
    client.post(approval, json={"decision": "approve"}).raise_for_status()
    before = _execution_state(fresh, goal_id)
    response = client.post(ROUTES[1].format(goal_id), json={"budget": {"max_steps": 0}})
    assert response.status_code == 409 and "resource budget: steps" in response.json()["detail"]
    assert _execution_state(fresh, goal_id) == before
    done = client.post(ROUTES[1].format(goal_id)).raise_for_status().json()["result"]
    assert done["goal"]["status"] == "completed"
