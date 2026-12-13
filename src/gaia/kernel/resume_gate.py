"""Admission checks specific to rerunning an existing goal."""

from __future__ import annotations

from collections.abc import Sequence

from gaia.kernel.policy_coordinator import PolicyCoordinator
from gaia.kernel.resource_budget import (
    RUN_MEMORY_WRITES,
    BudgetExceededError,
    BudgetSnapshot,
    ResourceBudget,
    ResourceBudgetTracker,
)
from gaia.security.permission_manager import Permission


def require_named_permissions(capabilities: Sequence[str], policy: PolicyCoordinator) -> None:
    """Recheck permission identifiers in order; other capabilities are routing labels."""
    for name in capabilities:
        if name in Permission and not policy.check_permission(Permission(name), None).allowed:
            raise RuntimeError(f"resume does not apply a stale permission: {name}")


def resume_tracker(
    snapshot: BudgetSnapshot,
    current: ResourceBudget,
    requested: ResourceBudget | None,
    *,
    nodes: int,
    context_items: int,
) -> ResourceBudgetTracker:
    """Tighten limits without resetting usage or charging a refused attempt."""
    if snapshot.exhausted_resource is not None:
        raise RuntimeError(
            f"resume does not continue an exhausted resource budget: {snapshot.exhausted_resource}"
        )
    limits = snapshot.budget.model_dump()
    overrides = requested.model_dump(exclude_unset=True) if requested else {}
    for caps in (current.model_dump(), overrides):
        for field, cap in caps.items():
            limits[field] = min(limits[field], cap)
    candidate = snapshot.model_copy(update={"budget": ResourceBudget(**limits)})

    # Check on a throwaway copy using the same counters as actual execution.
    # The current planner runs one agent per node. A rerun also needs time
    # headroom, retained working context and two writes, but not necessarily a tool.
    probe = ResourceBudgetTracker.restore(candidate.model_copy())
    try:
        probe.consume(
            steps=nodes,
            model_calls=nodes,
            wall_ms=1,
            context_items=max(0, min(context_items, candidate.budget.max_context_items)),
            memory_writes=RUN_MEMORY_WRITES,
        )
    except BudgetExceededError as exc:
        raise RuntimeError(
            f"resume does not continue an exhausted resource budget: {exc.resource}"
        ) from exc
    return ResourceBudgetTracker.restore(candidate)
