"""GAIA Core Runtime composition root and task submission API."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from gaia.agents.agent_registry import AgentRegistry, create_default_agent_registry
from gaia.capabilities.capability_router import CapabilityRouter, create_default_capability_router
from gaia.continuity.journal import ContinuityJournal
from gaia.continuity.records import Checkpoint
from gaia.continuity.store import ContinuityStore
from gaia.core.event_bus import EventBus
from gaia.core.session import Session, SessionManager
from gaia.kernel.checkpoint_restore import finish_projection, require_migration_projection, rollback
from gaia.kernel.config import KernelConfig, load_kernel_config
from gaia.kernel.kernel import CognitiveKernel, create_cognitive_kernel
from gaia.kernel.resource_budget import ResourceBudget
from gaia.memory.store import MemoryStore, create_memory_store
from gaia.models.catalog import ModelCatalog, create_model_catalog
from gaia.orchestrator.aggregator import AggregatedResponse
from gaia.orchestrator.engine import Orchestrator, create_orchestrator
from gaia.organism.organism import MemoryOrganism
from gaia.security.field_cipher import FieldCipher
from gaia.security.permission_manager import Permission, PermissionManager
from gaia.security.policy import SecurityPolicy, create_security_policy
from gaia.skills.manifest import operator_keys
from gaia.skills.registry import SkillRegistry, resource

DEFAULT_KERNEL_DB_PATH = Path(".gaia/kernel.sqlite3")


class RuntimeStatus(BaseModel):
    """Observable runtime status for health checks and operator tooling."""

    runtime_id: str
    state: str = "ready"
    configured: bool = True
    agents: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    local_first: bool = True
    kernel_status: str = "idle"
    kernel_id: str | None = None
    kernel_durable: bool = False
    continuity: str = "unavailable"
    memory_organism: str = "unavailable"


class TaskRequest(BaseModel):
    """Runtime task submission request."""

    task: str
    session_id: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    budget: ResourceBudget | None = None


class JsonFormatter(logging.Formatter):
    """Minimal structured log formatter for runtime logs."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        return json.dumps(payload, default=str)


class GaiaRuntime(BaseModel):
    """GAIA runtime dependency graph for local-first execution."""

    runtime_id: str = Field(default_factory=lambda: str(uuid4()))
    config_dir: Path
    orchestrator: Orchestrator
    agent_registry: AgentRegistry
    capability_router: CapabilityRouter
    model_catalog: ModelCatalog
    memory_store: MemoryStore
    security_policy: SecurityPolicy
    permission_manager: PermissionManager = Field(default_factory=PermissionManager)
    sessions: SessionManager = Field(default_factory=SessionManager)
    kernel: CognitiveKernel
    event_bus: EventBus = Field(default_factory=EventBus)
    kernel_config: KernelConfig = Field(default_factory=KernelConfig)
    organism: MemoryOrganism | None = None
    skills: SkillRegistry | None = None

    model_config = {"arbitrary_types_allowed": True}

    def status(self) -> RuntimeStatus:
        """Return a typed status snapshot suitable for CLI and API surfaces."""
        kernel_state = self.kernel.status()
        persistence = kernel_state.details.get("persistence", {})
        durable = bool(persistence.get("durable")) if isinstance(persistence, dict) else False
        return RuntimeStatus(
            runtime_id=self.runtime_id,
            agents=self.agent_registry.list_agent_names(),
            capabilities=[
                capability.name for capability in self.capability_router.list_capabilities()
            ],
            local_first=self.model_catalog.local_first,
            kernel_status=kernel_state.status.value,
            kernel_id=kernel_state.kernel_id,
            kernel_durable=durable,
            continuity=(
                "unavailable"
                if self.kernel.continuity is None
                else self.kernel.continuity.capability_status()
            ),
            memory_organism=(
                "unavailable" if self.organism is None else self.organism.capability_status()
            ),
        )

    async def submit_task(self, request: TaskRequest) -> AggregatedResponse:
        """Accept a user task through the Cognitive Kernel control plane."""
        session = await self.sessions.get_or_create(request.session_id)
        self.persist_session(session)
        result = await self.kernel.run(
            request.task,
            session.id,
            request.capabilities,
            budget=request.budget,
            metadata=request.metadata,
        )
        if self.organism is not None:
            project_id = request.metadata.get("project_id")
            self.organism.record_kernel_outcome(
                objective=request.task,
                answer=result.response.answer,
                status=result.response.status,
                session_id=session.id,
                execution_id=result.goal.id,
                project_id=project_id if isinstance(project_id, str) else None,
            )
        return result.response

    def persist_session(self, session: Session) -> Session:
        """Write session identity into the continuity journal when one is configured."""
        journal = self.kernel.continuity
        if journal is None:
            return session
        return journal.remember_session(session)

    def rollback_checkpoint(
        self, checkpoint_id: str, *, expected_head_id: str | None = None
    ) -> Checkpoint:
        """Restore journal and kernel together, without restoring session authority."""
        cp = rollback(self.kernel, checkpoint_id, expected_head_id)
        self._refresh_journal_sessions()
        return cp

    def finish_pending_restore(self) -> None:
        """Complete an already authorized restore before serving a subsequent request."""
        if self.kernel.projection_incomplete and finish_projection(self.kernel):
            self._refresh_journal_sessions()

    def _refresh_journal_sessions(self) -> None:
        assert self.kernel.continuity is not None
        # Sessions created after the checkpoint are intentionally not erased.
        for session in self.kernel.continuity.store.list_sessions():
            self.sessions.remember(session)


def create_runtime(
    config_dir: Path | str = Path("config"),
    *,
    kernel_db_path: Path | str = ":memory:",
    grant_local_kernel_admin: bool | None = None,
    continuity_path: Path | str | None = None,
    organism_path: Path | str | None = None,
    data_key: bytes | None = None,
    repository_root: Path | str | None = None,
    skills_db: Path | None = None,
    allowed_skills: Sequence[str] = (),
    skill_trust_file: Path | None = None,
) -> GaiaRuntime:
    """Create the default GAIA runtime composition.

    ``kernel_db_path`` defaults to an in-memory SQLite database for isolated tests.
    Production entrypoints should pass ``DEFAULT_KERNEL_DB_PATH``. The continuity
    journal and memory organism stay opt-in. When both a kernel database and a
    journal are set, KernelStore remains the live goal store and the journal
    records recovery on top of it.
    """
    config_root = Path(config_dir)
    kernel_config = load_kernel_config(config_root)
    agent_registry = create_default_agent_registry()
    capability_router = create_default_capability_router(agent_registry=agent_registry)
    model_catalog = create_model_catalog()
    memory_store = create_memory_store()
    security_policy = create_security_policy()
    permission_manager = PermissionManager()
    permission_manager.grant(Permission.KERNEL_READ, "*", "local kernel operator")
    if (allowed_skills or skill_trust_file is not None) and skills_db is None:
        raise ValueError("skill configuration requires skills_db")
    for ref in allowed_skills:
        permission_manager.grant(
            Permission.SKILL_INVOKE, resource(ref), "operator enabled exact skill version",
            human_approved=True,
        )
    skills = (
        None if skills_db is None
        else SkillRegistry(skills_db, permission_manager, operator_keys(skill_trust_file))
    )
    admin_grant = (
        grant_local_kernel_admin
        if grant_local_kernel_admin is not None
        else kernel_db_path != ":memory:"
    )
    if admin_grant:
        permission_manager.grant(
            Permission.KERNEL_ADMIN,
            "*",
            "local durable kernel operator",
            human_approved=True,
        )
        permission_manager.grant(
            Permission.KERNEL_DELETE,
            "*",
            "local durable kernel operator",
            human_approved=True,
        )
        permission_manager.grant(
            Permission.KERNEL_BACKUP,
            "*",
            "local durable kernel operator",
            human_approved=True,
        )
    event_bus = EventBus()
    orchestrator = create_orchestrator(
        capability_router=capability_router,
        memory_store=memory_store,
        security_policy=security_policy,
        agent_registry=agent_registry,
    )
    cipher = FieldCipher(data_key) if data_key is not None else None
    continuity: ContinuityJournal | None = None
    if continuity_path is not None:
        store = ContinuityStore(continuity_path, cipher=cipher)
        model_id, model_configuration, tool_policy = _continuity_environment(
            model_catalog,
            security_policy,
        )
        continuity = ContinuityJournal(
            store,
            store.recover(),
            event_bus=event_bus,
            repository_root=None if repository_root is None else Path(repository_root),
            model_id=model_id,
            model_configuration=model_configuration,
            tool_policy=tool_policy,
        )
    kernel = create_cognitive_kernel(
        orchestrator=orchestrator,
        security_policy=security_policy,
        permission_manager=permission_manager,
        default_budget=kernel_config.budgets,
        kernel_db_path=kernel_db_path,
        event_bus=event_bus,
        continuity=continuity,
    )
    organism = MemoryOrganism(organism_path, cipher=cipher) if organism_path is not None else None
    if organism is not None and continuity is not None:
        organism.bind_continuity(continuity.store)
    runtime = GaiaRuntime(
        config_dir=config_root,
        orchestrator=orchestrator,
        agent_registry=agent_registry,
        capability_router=capability_router,
        model_catalog=model_catalog,
        memory_store=memory_store,
        security_policy=security_policy,
        permission_manager=permission_manager,
        kernel=kernel,
        event_bus=event_bus,
        kernel_config=kernel_config,
        organism=organism,
        skills=skills,
    )
    if continuity is not None:
        continuity.runtime_environment = lambda: _continuity_environment(
            runtime.model_catalog, kernel.policy.security_policy
        )
        continuity.migration_guard = lambda: require_migration_projection(kernel)
        for persisted in continuity.store.list_sessions():
            if runtime.sessions.get(persisted.id) is None:
                runtime.sessions.remember(persisted)
    return runtime


def _continuity_environment(
    catalog: ModelCatalog,
    policy: SecurityPolicy,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Capture the local model and tool policy observed by a continuity journal."""
    local = [provider for provider in catalog.enabled_providers() if provider.local]
    model_id = local[0].name if local else ""
    return (
        model_id,
        catalog.model_dump(mode="json"),
        {
            "sandbox_required": policy.sandbox_required,
            "human_override_available": policy.human_override_available,
            "blocked_terms": list(policy.blocked_terms),
        },
    )
