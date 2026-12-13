"""Reconcile the verified journal receipt with the live kernel projection."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from gaia.continuity.codec import json_object, sha256_text
from gaia.continuity.errors import ContinuityIntegrityError
from gaia.continuity.records import Checkpoint
from gaia.kernel.resource_budget import BudgetSnapshot, ResourceBudgetTracker
from gaia.security.permission_manager import Permission

if TYPE_CHECKING:
    from gaia.kernel.kernel import CognitiveKernel


def _store_key(kernel: CognitiveKernel) -> str:
    path = kernel.store.db_path
    return sha256_text(str(path if str(path) == ":memory:" else path.resolve()))


def _consistent_work(kernel: CognitiveKernel) -> set[str]:
    assert kernel.continuity is not None
    live = {g.id: g for g in kernel.goals.list_goals()}
    persisted = {g.id: g for g in kernel.store.list_goals()}
    recorded = {g.id: g for g in kernel.continuity.store.list_goals()}
    if live != persisted or persisted != recorded:
        raise ContinuityIntegrityError("kernel and journal goals disagree")
    contexts = {c.goal_id: c for c in kernel.continuity.store.list_contexts()}
    for goal_id in live:
        context = contexts.get(goal_id)
        if kernel.contexts.get(goal_id) != context or kernel.store.get_context(goal_id) != (
            context.model_dump(mode="json") if context else None
        ):
            raise ContinuityIntegrityError("kernel and journal contexts disagree")
    return set(live)


def require_migration_projection(kernel: CognitiveKernel) -> None:
    """A migration records current state, not just the journal's idea of it."""
    assert kernel.continuity is not None
    if kernel.execution_in_progress or kernel.projection_incomplete:
        raise ContinuityIntegrityError("kernel execution or projection is active")
    journal = kernel.continuity.store
    tasks = {t.goal_id: t for t in journal.list_tasks()}
    for goal_id in _consistent_work(kernel):
        tracker = kernel._budgets.get(goal_id)
        task = tasks.get(goal_id)
        current = tracker.snapshot.model_dump(mode="json") if tracker else None
        if (
            kernel.store.get_budget(goal_id) != current
            or (task.budget or None if task else None) != current
        ):
            raise ContinuityIntegrityError("kernel and journal budgets disagree")


def finish_projection(kernel: CognitiveKernel) -> bool:
    """Replay either side of the inter-database commit boundary before accepting work."""
    journal = kernel.continuity
    if journal is None:
        return False
    pending = journal.store.pending_projection(_store_key(kernel))
    if pending is None:
        kernel.projection_incomplete = False
        return False
    kernel.projection_incomplete = True
    cp = journal.store.verified_projection(pending)
    payload = json_object(cp.payload_json or "")
    receipt = payload.get("restore")
    if cp.reason != "rollback" or not isinstance(receipt, dict) or not receipt.get("kernel_before"):
        raise ContinuityIntegrityError("pending restore lacks a kernel precondition")
    from gaia.continuity.restore import RestoreBody

    body = RestoreBody.model_validate(payload)
    budgets = {t.goal_id: t.budget for t in body.task_runs if t.budget}
    trackers = {
        key: ResourceBudgetTracker.restore(BudgetSnapshot.model_validate(data))
        for key, data in budgets.items()
    }
    kernel.store.project_restore(
        body.goals, body.contexts, budgets, expected_before=receipt["kernel_before"]
    )
    kernel.goals.replace_all(body.goals)
    kernel.contexts.replace_all(body.contexts)
    kernel._budgets = trackers
    kernel.interrupts.discard_absent({g.id for g in body.goals})
    if journal.store.checkpoint_witness is not None:
        journal.store.checkpoint_witness(cp)
    journal.store.acknowledge_projection(pending)
    kernel.projection_incomplete = False
    return True


def rollback(
    kernel: CognitiveKernel, checkpoint_id: str, expected_head_id: str | None
) -> Checkpoint:
    journal = kernel.continuity
    if journal is None:
        raise ContinuityIntegrityError("rollback requires a continuity journal")
    kernel.policy.permission_manager.require(Permission.KERNEL_ADMIN, checkpoint_id, "rollback")
    if kernel.execution_in_progress:
        raise ContinuityIntegrityError("cannot restore while a run is active")
    finish_projection(kernel)
    kernel_before = kernel.store.projection_hash()
    # Never discard kernel-only state from a different restore/import. A rollback
    # replaces a projection; it is not a way to resolve conflicting authorities.
    budgets: dict[str, list[dict[str, Any]]] = {}
    for goal_id in _consistent_work(kernel):
        tracker = kernel._budgets.get(goal_id)
        stored = kernel.store.get_budget(goal_id)
        # A nonempty journal budget may be stale relative to a lost live
        # ledger. Rehydrate at startup, never silently refill it at rollback.
        if (tracker is None) != (stored is None):
            raise ContinuityIntegrityError("kernel resource budget is missing")
        if tracker and stored is not None:
            budgets[goal_id] = [tracker.snapshot.model_dump(mode="json"), stored]
    cp = journal.rollback(
        checkpoint_id,
        kernel_id=kernel.state.kernel_id,
        expected_head_id=expected_head_id,
        live_budgets=budgets,
        kernel_store_key=_store_key(kernel),
        kernel_before=kernel_before,
    )
    finish_projection(kernel)
    return cp
