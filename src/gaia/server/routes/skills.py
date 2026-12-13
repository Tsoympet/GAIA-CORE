"""Trusted-local skill data API. Install, trust, and revocation are not HTTP operations."""

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from gaia.skills.manifest import MAX_TEXT_BYTES, SkillConflict, SkillError, SkillMissing
from gaia.skills.registry import Receipt, SkillInfo, SkillRegistry

router = APIRouter(prefix="/skills", tags=["skills"])


def _registry(request: Request) -> Iterator[SkillRegistry]:
    skills = request.app.state.runtime.skills
    if not isinstance(skills, SkillRegistry):
        raise HTTPException(503, "local skills are not configured")
    try:
        yield skills
    except PermissionError as exc:
        raise HTTPException(403, "permission denied") from exc
    except SkillMissing as exc:
        raise HTTPException(404, str(exc)) from exc
    except SkillConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except SkillError as exc:
        raise HTTPException(422, str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "skills database unavailable") from exc


Registry = Annotated[SkillRegistry, Depends(_registry)]


@router.get("/receipts/{request_id}")
def receipt(request_id: str, registry: Registry) -> Receipt:
    return registry.receipt(request_id)


@router.get("/{ref}")
def inspect(ref: str, registry: Registry) -> SkillInfo:
    return registry.inspect(ref)


@router.post(
    "/{ref}/invoke/{request_id}",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "text/plain": {"schema": {"type": "string", "description": "UTF-8 input text"}}
            },
        }
    },
)
async def invoke(ref: str, request_id: str, request: Request, registry: Registry) -> Receipt:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "text/plain":
        raise HTTPException(415, "expected text/plain UTF-8 data")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_TEXT_BYTES:
            raise HTTPException(413, "input byte limit exceeded")
        data.extend(chunk)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "input must be valid UTF-8") from exc
    return await run_in_threadpool(registry.invoke, ref, request_id, text)
