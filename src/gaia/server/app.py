"""FastAPI application for the first runnable GAIA backend."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from gaia.core.runtime import GaiaRuntime, TaskRequest, create_runtime
from gaia.memory import MemoryManager
from gaia.memory.sqlite_graph import SQLiteFactGraph
from gaia.memory.sqlite_index import SQLiteVectorIndex
from gaia.memory.vector_store import InMemoryVectorStore
from gaia.orchestrator.aggregator import AggregatedResponse
from gaia.orchestrator.engine import OrchestrationPlan
from gaia.research.store import DEFAULT_RESEARCH_DB, CampaignStore
from gaia.server.deps import GaiaServices, get_services
from gaia.server.routes import ROUTERS
from gaia.tools import ToolCatalog

logger = logging.getLogger(__name__)


async def _finish_pending_restore(request: Request) -> None:
    """Don't serve stale kernel state if the previous mirror commit failed."""
    if not (
        request.url.path.startswith("/kernel/") or request.url.path in {"/tasks", "/runtime/status"}
    ):
        return
    try:
        request.app.state.runtime.finish_pending_restore()
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        raise HTTPException(503, "pending kernel restore projection could not complete") from exc


class TaskResponse(BaseModel):
    """API response for submitted tasks."""

    runtime_id: str
    result: AggregatedResponse


class VersionResponse(BaseModel):
    """Version and service metadata for operators and clients."""

    name: str = "GAIA Core Runtime"
    version: str = "0.1.0"
    api_version: str = "v1"
    local_first: bool = True
    license: str = "Apache-2.0"


class PlanRequest(BaseModel):
    """Request body for plan-only orchestration."""

    objective: str
    capabilities: list[str] = Field(default_factory=list)


def create_app(
    runtime: GaiaRuntime | None = None,
    *,
    fact_db: Path | None = None,
    phase4_db: Path | None = None,
    research_db: Path = DEFAULT_RESEARCH_DB,
) -> FastAPI:
    """Create a configured GAIA FastAPI app.

    When ``runtime`` is omitted an in-memory kernel store is used. Production
    CLI/server entrypoints should pass a runtime created with
    ``DEFAULT_KERNEL_DB_PATH`` for durable goal persistence. Pass ``fact_db``
    to persist symbolic facts, consent, and deletion requests, and ``phase4_db``
    to persist scoped records and their hashed vectors. Omitting either path
    keeps that store in memory.
    """
    runtime = runtime or create_runtime(config_dir=Path("config"))
    app = FastAPI(
        title="GAIA Core Runtime", version="0.1.0", dependencies=[Depends(_finish_pending_restore)]
    )
    # The packaged desktop UI is served by Tauri, not the Vite dev proxy.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["tauri://localhost"],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
    )
    app.state.runtime = runtime
    app.state.research = CampaignStore(research_db)  # Opens on first research operation only.
    memory = MemoryManager(
        vector_store=(
            SQLiteVectorIndex(phase4_db) if phase4_db is not None else InMemoryVectorStore()
        ),
        fact_graph=SQLiteFactGraph(fact_db) if fact_db is not None else None,
    )
    app.state.services = GaiaServices(
        permissions=runtime.permission_manager,
        security_policy=runtime.security_policy,
        memory=memory,
        tools=ToolCatalog(skills=runtime.skills),
    )
    app.dependency_overrides[get_services] = lambda: app.state.services

    for router in ROUTERS:
        app.include_router(router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        logger.info("health_check", extra={"runtime_id": runtime.runtime_id})
        return {"status": "ok", "runtime_id": runtime.runtime_id}

    @app.get("/version", response_model=VersionResponse)
    async def version() -> VersionResponse:
        return VersionResponse(local_first=runtime.status().local_first)

    @app.get("/runtime/status")
    async def runtime_status() -> dict[str, object]:
        return runtime.status().model_dump(mode="json")

    @app.get("/agents")
    async def agents() -> dict[str, Any]:
        return {
            "agents": [
                descriptor.model_dump(mode="json")
                for descriptor in runtime.agent_registry.list_descriptors()
            ]
        }

    @app.get("/capabilities")
    async def capabilities() -> dict[str, Any]:
        return {
            "capabilities": [
                capability.model_dump(mode="json")
                for capability in runtime.capability_router.list_capabilities()
            ]
        }

    @app.get("/runtime/memory/status")
    async def runtime_memory_status() -> dict[str, Any]:
        """Return append-only orchestration-event memory status.

        Scoped user/project memory remains available at ``/memory/status`` through
        the canonical memory router.
        """
        return {
            "status": "ok",
            "backend": "in-memory",
            "records": len(runtime.memory_store.records),
            "append_only": True,
        }

    @app.post("/tasks", response_model=TaskResponse)
    async def submit_task(request: TaskRequest) -> TaskResponse:
        try:
            logger.info("task_submitted", extra={"session_id": request.session_id})
            result = await runtime.submit_task(request)
            return TaskResponse(runtime_id=runtime.runtime_id, result=result)
        except ValueError as exc:
            logger.warning("task_rejected", extra={"error": str(exc)})
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("task_failed")
            raise HTTPException(status_code=500, detail="GAIA task execution failed") from exc

    @app.post("/orchestrator/plan", response_model=OrchestrationPlan)
    async def plan(request: PlanRequest) -> OrchestrationPlan:
        try:
            return await runtime.orchestrator.plan(request.objective, request.capabilities)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


app = create_app()
