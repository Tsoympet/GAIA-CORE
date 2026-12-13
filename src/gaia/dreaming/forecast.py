"""Passive room-forecast protocol v1. Its closed adapter has no I/O or action interface."""

from typing import Annotated, Final, Literal

from pydantic import Field

from gaia.dreaming.no_action_guard import IdleOperation, NoActionGuard
from gaia.evidence.codec import canonical_json, sha256_text
from gaia.research.models import CampaignKey, Digest, Key, Record
from gaia.research.protocol import Conflict, IntegrityError, digest

# (indoor, outdoor), in hundredths of a degree Celsius. Hand-authored synthetic
# observations, not telemetry. Each prediction sees only the current pair.
ROOM_V1: Final = (
    (2000, 1600),
    (1902, 1600),
    (1824, 1700),
    (1796, 1900),
    (1820, 2100),
    (1891, 2200),
    (1966, 2300),
    (2051, 2400),
    (2136, 2200),
    (2154, 2000),
    (2114, 1800),
    (2039, 1700),
    (1953, 1700),
)


class Persistence(Record):
    kind: Literal["persistence"] = "persistence"


class Passive(Record):
    kind: Literal["passive-relaxation"] = "passive-relaxation"
    divisor: Annotated[int, Field(strict=True, ge=2, le=16)]


Model = Annotated[Persistence | Passive, Field(discriminator="kind")]
Budget = Annotated[int, Field(strict=True, ge=1, le=24)]


class Profile(Record):
    generation: int = Field(ge=0, default=0)
    model: Model = Persistence()
    accepted_from: Key | None = None


class Manifest(Record):
    key: CampaignKey
    protocol: Literal["room-forecast-v1"] = "room-forecast-v1"
    scenario: Literal["synthetic-room-v1"] = "synthetic-room-v1"
    dataset_sha256: Digest
    baseline: Profile
    candidate: Passive
    one_step_forecasts_per_model: Literal[12] = 12
    error_unit: Literal["centi_celsius"] = "centi_celsius"
    metrics: tuple[Literal["sum_absolute_error"], Literal["max_absolute_error"]] = (
        "sum_absolute_error",
        "max_absolute_error",
    )
    acceptance_rule: Literal["lower_sum_and_no_worse_max"] = "lower_sum_and_no_worse_max"
    prediction_budget_per_pass: Budget
    max_replays: Literal[2] = 2


class Score(Record):
    forecast_centi_c: tuple[int, ...]
    sum_absolute_error: int = Field(ge=0)
    max_absolute_error: int = Field(ge=0)


class Result(Record):
    classification: Literal["untrusted_simulation"] = "untrusted_simulation"
    manifest_sha256: Digest
    baseline: Score
    candidate: Score
    predictions_used: int
    meets_rule: bool


def dataset_digest() -> str:
    return sha256_text(canonical_json(ROOM_V1))


def predict(model: Model, indoor: int, outdoor: int) -> int:
    """Fixed integer arithmetic, with floor division toward negative infinity."""
    if isinstance(model, Persistence):
        return indoor
    return indoor + (outdoor - indoor) // model.divisor


def _score(model: Model) -> Score:
    forecasts = tuple(predict(model, indoor, outdoor) for indoor, outdoor in ROOM_V1[:-1])
    errors = [abs(f - row[0]) for f, row in zip(forecasts, ROOM_V1[1:], strict=True)]
    return Score(
        forecast_centi_c=forecasts, sum_absolute_error=sum(errors), max_absolute_error=max(errors)
    )


def evaluate(manifest: Manifest, guard: NoActionGuard) -> Result:
    guard.require(IdleOperation.SIMULATE)
    if dataset_digest() != manifest.dataset_sha256:
        raise IntegrityError("scenario does not match the frozen dataset digest")
    if len(ROOM_V1) - 1 != manifest.one_step_forecasts_per_model:
        raise IntegrityError("scenario does not match the frozen number of steps")
    cost = 2 * manifest.one_step_forecasts_per_model
    if cost > manifest.prediction_budget_per_pass:
        raise Conflict(f"evaluation requires {cost} predictions; frozen budget is insufficient")
    baseline, candidate = _score(manifest.baseline.model), _score(manifest.candidate)
    return Result(
        manifest_sha256=digest(manifest),
        baseline=baseline,
        candidate=candidate,
        predictions_used=cost,
        meets_rule=candidate.sum_absolute_error < baseline.sum_absolute_error
        and candidate.max_absolute_error <= baseline.max_absolute_error,
    )
