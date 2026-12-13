"""Admission and reconciliation of historical checkpoint data (never authority)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from gaia.continuity.errors import ContinuityIntegrityError
from gaia.continuity.records import TaskRun
from gaia.continuity.task_state import TaskState
from gaia.core.session import Session
from gaia.kernel.context_manager import WorkingContext
from gaia.kernel.goal_manager import Goal, GoalStatus
from gaia.kernel.resource_budget import BudgetSnapshot, ResourceBudget

FINAL = {GoalStatus.BLOCKED, GoalStatus.CANCELLED, GoalStatus.COMPLETED, GoalStatus.FAILED}
FINAL_TASKS = {
    TaskState.BLOCKED,
    TaskState.CANCELLED,
    TaskState.COMPLETED,
    TaskState.FAILED,
    TaskState.QUARANTINED,
    TaskState.ROLLED_BACK,
}


class RestoreBody(BaseModel):
    """All supported payload revisions have these three required row groups."""

    goals: list[Goal]
    contexts: list[WorkingContext]
    task_runs: list[TaskRun]
    sessions: list[Session] | None = None  # not recorded in v1

    def reconcile(
        self,
        *,
        goals: list[Goal],
        tasks: list[TaskRun],
        sessions: list[Session],
        live_budgets: dict[str, list[dict[str, Any]]] | None,
        observed: bool,
    ) -> None:
        current = {g.id: g for g in goals}
        target = {g.id: g for g in self.goals}
        task_map = {t.goal_id: t for t in tasks}
        if (
            len(target) != len(self.goals)
            or len({c.goal_id for c in self.contexts}) != len(self.contexts)
            or len({t.goal_id for t in self.task_runs}) != len(self.task_runs)
            or len({t.task_id for t in self.task_runs}) != len(self.task_runs)
        ):
            raise ContinuityIntegrityError("checkpoint contains duplicate goal, context or task")
        for g in self.goals:
            now = current.get(g.id)
            if now is None:
                raise ContinuityIntegrityError("rollback cannot resurrect a removed goal")
            if (g.objective, g.capabilities, g.session_id, g.created_at) != (
                now.objective,
                now.capabilities,
                now.session_id,
                now.created_at,
            ):
                raise ContinuityIntegrityError("goal identity or action changed since checkpoint")
            if now.status in FINAL | {GoalStatus.WAITING_FOR_USER} and g.status != now.status:
                raise ContinuityIntegrityError("cannot undo a terminal or waiting decision")
            if g.status not in FINAL and not observed:
                raise ContinuityIntegrityError("unfinished work lacks a verified environment")
        for c in self.contexts:
            if c.goal_id not in target or c.session_id != target[c.goal_id].session_id:
                raise ContinuityIntegrityError("checkpoint context has no matching goal/session")
        if {t.goal_id for t in self.task_runs} != (target.keys() & task_map.keys()):
            raise ContinuityIntegrityError("checkpoint task set differs from current bindings")
        for t in self.task_runs:
            live = task_map[t.goal_id]
            g = target[t.goal_id]
            if (g.status in FINAL or t.state in FINAL_TASKS) and g.status.value != t.state.value:
                raise ContinuityIntegrityError("goal and task disagree on terminal state")
            if (t.task_id, t.action_fingerprint, t.session_id, t.objective) != (
                live.task_id,
                live.action_fingerprint,
                g.session_id,
                g.objective,
            ):
                raise ContinuityIntegrityError("checkpoint task action or binding differs")
            if live.state in FINAL_TASKS | {TaskState.WAITING_FOR_USER} and live.state != t.state:
                raise ContinuityIntegrityError("rollback cannot undo a terminal or waiting task")
            budgets = list((live_budgets or {}).get(t.goal_id, []))
            if live_budgets is not None and not budgets and g.status not in FINAL:
                raise ContinuityIntegrityError("unfinished work lacks a live kernel budget")
            if live.budget:
                budgets.append(live.budget)
            if budgets:
                if t.budget:
                    budgets.append(t.budget)
                t.budget = restrictive_budget(budgets)
            elif g.status not in FINAL:
                raise ContinuityIntegrityError("unfinished work has no current resource budget")
            else:
                t.budget = {}  # never import a historical allowance as a live balance
        if any(g.id not in task_map and g.status not in FINAL for g in self.goals):
            raise ContinuityIntegrityError("unfinished work has no current task")

        # A session id can authorize access to scoped state outside this journal.
        # Preserve current identities (and sessions created after publication).
        current_sessions = {s.id: s for s in sessions}
        restored_sessions = self.sessions or []
        if len({s.id for s in restored_sessions}) != len(restored_sessions):
            raise ContinuityIntegrityError("duplicate checkpoint session")
        for old in restored_sessions:
            now_session = current_sessions.get(old.id)
            if now_session is None or (
                now_session.user_id,
                now_session.workspace_id,
                now_session.created_at,
            ) != (old.user_id, old.workspace_id, old.created_at):
                raise ContinuityIntegrityError("session identity changed since checkpoint")


def restrictive_budget(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Use the tightest limits and highest charges from complete recorded ledgers."""
    snapshots = []
    for data in sources:
        if (
            BudgetSnapshot.model_fields.keys() != data.keys()
            or not isinstance(data["budget"], dict)
            or ResourceBudget.model_fields.keys() != data["budget"].keys()
        ):
            raise ContinuityIntegrityError("incomplete or unknown resource budget")
        counters = [v for k, v in data.items() if k.endswith("_used")]
        if any(type(n) is not int or n < 0 for n in [*counters, *data["budget"].values()]):
            raise ContinuityIntegrityError("invalid resource counters or limits")
        snapshots.append(BudgetSnapshot.model_validate(data))
    result = snapshots[0].model_dump(mode="json")
    for key in BudgetSnapshot.model_fields:
        if key.endswith("_used"):
            result[key] = max(getattr(s, key) for s in snapshots)
    for key in ResourceBudget.model_fields:
        result["budget"][key] = min(getattr(s.budget, key) for s in snapshots)
    result["exhausted_resource"] = next(
        (s.exhausted_resource for s in snapshots if s.exhausted_resource), None
    )
    result["started_at"] = min(s.started_at for s in snapshots)
    result["updated_at"] = max(s.updated_at for s in snapshots)
    return BudgetSnapshot.model_validate(result).model_dump(mode="json")
