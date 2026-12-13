"""Local operator API for versioned workspace requirements, decisions and evidence."""

from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from gaia.server.deps import GaiaServices, get_services
from gaia.workspaces.project_models import (
    Change,
    CreateLink,
    CreateRecord,
    Kind,
    ProjectLink,
    ProjectRecord,
    RecordDetail,
    ReviseRecord,
)
from gaia.workspaces.project_store import (
    InvalidChange,
    ProjectConflict,
    ProjectNotFound,
    SQLiteProjectStore,
)

router = APIRouter(prefix="/workspaces/{workspace_id}/project", tags=["project intelligence"])


def _projects(
    services: Annotated[GaiaServices, Depends(get_services)],
) -> Iterator[SQLiteProjectStore]:
    try:
        yield services.workspaces.projects
    except ProjectNotFound as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except ProjectConflict as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except InvalidChange as exc:
        raise HTTPException(422, detail=str(exc)) from exc


Store = Annotated[SQLiteProjectStore, Depends(_projects)]
Limit = Annotated[int, Query(ge=1, le=200)]


@router.post("/records")
def create_record(workspace_id: str, request: CreateRecord, store: Store) -> ProjectRecord:
    return store.create(workspace_id, request)


@router.get("/records")
def list_records(
    workspace_id: str,
    store: Store,
    kind: Kind | None = None,
    q: Annotated[str, Query(max_length=8000)] = "",
    limit: Limit = 100,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
) -> list[ProjectRecord]:
    return store.list_records(workspace_id, kind=kind, q=q, limit=limit, offset=offset)


@router.get("/records/{record_id}")
def inspect_record(workspace_id: str, record_id: UUID, store: Store) -> RecordDetail:
    return store.inspect(workspace_id, record_id)


@router.post("/records/{record_id}/revisions")
def revise_record(
    workspace_id: str, record_id: UUID, request: ReviseRecord, store: Store
) -> ProjectRecord:
    return store.revise(workspace_id, record_id, request)


@router.post("/links")
def link_records(workspace_id: str, request: CreateLink, store: Store) -> ProjectLink:
    return store.link(workspace_id, request)


@router.get("/history")
def history(
    workspace_id: str,
    store: Store,
    record_id: UUID | None = None,
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Limit = 100,
) -> list[Change]:
    return store.history(workspace_id, record_id=record_id, before=before, limit=limit)
