"""Trusted-local research API. Sources arrive as data, never server-side paths or URLs."""

import json
from collections.abc import Callable, Coroutine, Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, Response
from fastapi.routing import APIRoute

from gaia.research.models import (
    CampaignKey,
    Key,
    Plan,
    Record,
    RecordedReview,
    Report,
    Review,
    Revision,
    SourceText,
)
from gaia.research.protocol import Conflict, IntegrityError, NotFound, render
from gaia.research.store import CampaignStore


class ResearchRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def validated(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Don't echo rejected source documents (including non-UTF-8 surrogates).
                detail = [{k: e[k] for k in ("loc", "msg", "type")} for e in exc.errors()]
                return Response(json.dumps({"detail": detail}), 422, media_type="application/json")

        return validated


router = APIRouter(
    prefix="/research/{owner}/{project}/campaigns", tags=["research"], route_class=ResearchRoute
)


def _store(request: Request) -> Iterator[CampaignStore]:
    try:
        yield request.app.state.research
    except NotFound as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(500, detail=str(exc)) from exc


def _key(owner: Key, project: Key, campaign: Key) -> CampaignKey:
    return CampaignKey(owner=owner, project=project, campaign=campaign)


Store = Annotated[CampaignStore, Depends(_store)]
Campaign = Annotated[CampaignKey, Depends(_key)]


class Submission(Record):
    """No client-supplied findings: submission always runs the frozen protocol."""


@router.get("")
def list_campaigns(owner: Key, project: Key, store: Store) -> list[str]:
    return store.list_campaigns(owner, project)


@router.put("/{campaign}")
def create_campaign(key: Campaign, body: Plan, store: Store) -> dict[str, str]:
    return store.create(key, body)


@router.get("/{campaign}")
def show_campaign(key: Campaign, store: Store) -> dict[str, object]:
    return store.show(key)


@router.put("/{campaign}/sources/{source}")
def attach(key: Campaign, source: Key, body: SourceText, store: Store) -> dict[str, str]:
    return store.attach(key, source, body)


@router.put("/{campaign}/reports/{revision}")
def submit(
    key: Campaign, revision: Revision, store: Store, body: Submission | None = None
) -> dict[str, object]:
    return store.submit(key, revision)


@router.put("/{campaign}/reports/{revision}/review")
def review(key: Campaign, revision: Revision, body: Review, store: Store) -> RecordedReview:
    return store.review(key, revision, body)


@router.get("/{campaign}/reports/{revision}")
def export(key: Campaign, revision: Revision, store: Store) -> Report:
    return store.report(key, revision)


@router.get("/{campaign}/reports/{revision}/text", response_class=PlainTextResponse)
def export_text(key: Campaign, revision: Revision, store: Store) -> str:
    return render(store.report(key, revision))
