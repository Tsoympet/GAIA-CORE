"""Local operator interface for the explicit, no-action forecast lab."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, cast

import typer
from pydantic import TypeAdapter

from gaia.dreaming.forecast import ROOM_V1, Passive, dataset_digest
from gaia.dreaming.forecast_lab import DEFAULT_LAB_DB, Decision, ForecastLab, Undo, receipt
from gaia.research.cli import ResearchGroup
from gaia.research.models import CampaignKey, Key

app = typer.Typer(cls=ResearchGroup, help="Compare fixed passive room forecasts, offline.")


@dataclass(frozen=True)
class Session:
    lab: ForecastLab
    owner: str
    project: str

    def key(self, trial: str) -> CampaignKey:
        return CampaignKey(owner=self.owner, project=self.project, campaign=trial)


def _session(ctx: typer.Context) -> Session:
    return cast(Session, ctx.obj)


def _print(value: object) -> None:
    typer.echo(json.dumps(value, indent=2))


@app.callback()
def scope(
    ctx: typer.Context,
    owner: Annotated[str, typer.Option(help="Experiment owner's local id.")],
    project: Annotated[str, typer.Option(help="Project sharing the simulation config.")],
    db: Path = DEFAULT_LAB_DB,
) -> None:
    ids: TypeAdapter[str] = TypeAdapter(Key)
    owner, project = ids.validate_python(owner), ids.validate_python(project)
    ctx.obj = Session(ForecastLab(db), owner, project)


@app.command()
def scenario() -> None:
    """Print the entire synthetic fixture (hundredths of a degree Celsius)."""
    _print(
        {
            "scenario": "synthetic-room-v1",
            "sha256": dataset_digest(),
            "columns": ["indoor_centi_c", "outdoor_centi_c"],
            "samples": ROOM_V1,
        }
    )


@app.command()
def freeze(ctx: typer.Context, trial: str, divisor: int = 4, budget: int = 24) -> None:
    """Freeze the current simulation baseline, passive candidate, metric rule and budget."""
    s = _session(ctx)
    _print(receipt(s.lab.freeze(s.key(trial), Passive(divisor=divisor), budget)))


@app.command()
def run(ctx: typer.Context, trial: str) -> None:
    """Perform the single bounded comparison; retries return the same evidence."""
    s = _session(ctx)
    _print(receipt(s.lab.run(s.key(trial))))


@app.command()
def replay(ctx: typer.Context, trial: str, number: int) -> None:
    """Recompute and compare to the saved SHA-256; each new replay uses a numbered slot."""
    s = _session(ctx)
    _print(receipt(s.lab.replay(s.key(trial), number)))


@app.command()
def review(
    ctx: typer.Context,
    trial: str,
    sha256: str,
    reviewer: str,
    decision: str,
    note: str,
) -> None:
    """Record accepted or changes_requested. Only acceptance changes the lab baseline."""
    s = _session(ctx)
    request = Decision.model_validate(
        {
            "reviewed_snapshot_sha256": sha256,
            "reviewer": reviewer,
            "decision": decision,
            "note": note,
        }
    )
    _print(receipt(s.lab.review(s.key(trial), request)))


@app.command()
def rollback(ctx: typer.Context, trial: str, operator: str, reason: str) -> None:
    """Restore the predecessor of the active accepted simulation config."""
    s = _session(ctx)
    _print(receipt(s.lab.rollback(s.key(trial), Undo(operator=operator, reason=reason))))


@app.command()
def active(ctx: typer.Context) -> None:
    """Inspect the model that will actually score the next experiment's baseline."""
    s = _session(ctx)
    _print(s.lab.active(s.owner, s.project).model_dump())


@app.command()
def show(ctx: typer.Context, trial: str) -> None:
    """Print the immutable evidence receipts for this trial, in order."""
    s = _session(ctx)
    _print(s.lab.show(s.key(trial)))
