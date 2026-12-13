"""Extract a single operator-supplied payload; never open a server-side path."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from gaia.multimodal.documents import (
    MAX_BYTES,
    DocumentLimit,
    DocumentReceipt,
    UnsupportedFormat,
    extract,
)
from gaia.multimodal.status import local_status
from gaia.server.deps import GaiaServices, get_services

router = APIRouter(prefix="/local", tags=["local runtime"])


@router.get("/status")
async def capabilities(
    services: Annotated[GaiaServices, Depends(get_services)],
) -> dict[str, object]:
    return await local_status(services.model_router)


@router.post(
    "/documents",
    response_model=DocumentReceipt,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"},
                }
            },
        }
    },
)
async def ingest(request: Request, name: Annotated[str, Query(max_length=255)]) -> DocumentReceipt:
    if request.headers.get("content-type", "").split(";")[0] != "application/octet-stream":
        raise HTTPException(415, "send the original bytes as application/octet-stream")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "source exceeds 1 MiB")
        data.extend(chunk)
    try:
        return await run_in_threadpool(extract, name, bytes(data))
    except DocumentLimit as exc:
        raise HTTPException(413, str(exc)) from exc
    except UnsupportedFormat as exc:
        raise HTTPException(415, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
