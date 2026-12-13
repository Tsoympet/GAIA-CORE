"""Operator commands for local research; stdout is reserved for the result/export."""

import json
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, cast

import typer
from pydantic import TypeAdapter, ValidationError
from typer.core import TyperGroup

from gaia.research.models import (
    MAX_SOURCE_BYTES,
    CampaignKey,
    Key,
    Plan,
    Report,
    Review,
    SourceText,
)
from gaia.research.protocol import ResearchError, render, verify
from gaia.research.store import DEFAULT_RESEARCH_DB, CampaignStore


class ResearchGroup(TyperGroup):
    def invoke(self, ctx: object) -> object:
        try:
            return super().invoke(cast(typer.Context, ctx))
        except ValidationError as exc:
            messages = [
                f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in exc.errors()
            ]
            typer.echo("; ".join(messages), err=True)
        except (ResearchError, OSError, UnicodeError, sqlite3.Error) as exc:
            typer.echo(str(exc), err=True)
        raise typer.Exit(1)


app = typer.Typer(cls=ResearchGroup, help="Run a scoped, offline field-comparison campaign.")


class OutputFormat(StrEnum):
    text = "text"
    json = "json"


@dataclass(frozen=True)
class Session:
    store: CampaignStore
    owner: str
    project: str

    def key(self, campaign: str) -> CampaignKey:
        return CampaignKey(owner=self.owner, project=self.project, campaign=campaign)


def _session(ctx: typer.Context) -> Session:
    return cast(Session, ctx.obj)


def _json(value: object) -> None:
    typer.echo(json.dumps(value, indent=2, ensure_ascii=False))


def _read(path: Path, limit: int) -> str:
    if not path.is_file():
        raise ResearchError("provide a regular local file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ResearchError(f"input file exceeds {limit} bytes")
    return data.decode("utf-8")  # Do not translate CRLF before hashing.


@app.callback()
def scope(
    ctx: typer.Context,
    owner: Annotated[str, typer.Option(help="Campaign owner's lowercase id.")],
    project: Annotated[str, typer.Option(help="Project's lowercase id.")],
    db: Path = DEFAULT_RESEARCH_DB,
) -> None:
    ids: TypeAdapter[str] = TypeAdapter(Key)
    ctx.obj = Session(CampaignStore(db), ids.validate_python(owner), ids.validate_python(project))


@app.command()
def create(ctx: typer.Context, campaign: str, plan_file: Path) -> None:
    """Freeze a baseline from a UTF-8 plan JSON file."""
    s = _session(ctx)
    plan = Plan.model_validate_json(_read(plan_file, 65_536))
    _json(s.store.create(s.key(campaign), plan))


@app.command("list")
def list_campaigns(ctx: typer.Context) -> None:
    """List campaign ids in this scope only."""
    s = _session(ctx)
    _json(s.store.list_campaigns(s.owner, s.project))


@app.command()
def show(ctx: typer.Context, campaign: str) -> None:
    """Inspect the frozen plan, collection progress and revision history."""
    s = _session(ctx)
    _json(s.store.show(s.key(campaign)))


@app.command()
def attach(ctx: typer.Context, campaign: str, source: str, file: Path) -> None:
    """Attach the exact bytes of a manifest source from a local UTF-8 file."""
    s = _session(ctx)
    _json(s.store.attach(s.key(campaign), source, SourceText(text=_read(file, MAX_SOURCE_BYTES))))


@app.command()
def submit(ctx: typer.Context, campaign: str, revision: int) -> None:
    """Freeze findings for review; the first revision is 1."""
    s = _session(ctx)
    _json(s.store.submit(s.key(campaign), revision))


@app.command()
def review(
    ctx: typer.Context, campaign: str, revision: int, reviewer: str, decision: str, note: str
) -> None:
    """Record a human review (accepted or changes_requested) with its rationale."""
    s = _session(ctx)
    result = Review.model_validate({"reviewer": reviewer, "decision": decision, "note": note})
    _json(s.store.review(s.key(campaign), revision, result).model_dump())


@app.command()
def export(
    ctx: typer.Context,
    campaign: str,
    revision: int,
    format: OutputFormat = OutputFormat.text,
) -> None:
    """Write a report to stdout. JSON includes the original sources for offline verification."""
    s = _session(ctx)
    report = s.store.report(s.key(campaign), revision)
    if format == "text":
        typer.echo(render(report), nl=False)
    else:
        _json(report.model_dump(mode="json"))


@app.command("verify")
def verify_export(ctx: typer.Context, package: Path) -> None:
    """Reproduce a JSON export offline, without opening the database."""
    s = _session(ctx)
    report = Report.model_validate_json(_read(package, 8 * 1024 * 1024))
    if report.snapshot.key != s.key(report.snapshot.key.campaign):
        raise ResearchError("report belongs to a different scope")
    verify(report)
    _json({"findings_reproduced": True, "snapshot_sha256": report.snapshot_sha256})
