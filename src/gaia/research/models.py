"""Version-one research protocol: a frozen manifest and literal field predictions."""

from __future__ import annotations

from hashlib import sha256
from typing import Annotated, Final, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

MAX_SOURCE_BYTES = 16_384
PROTOCOL: Final = "gaia-field-comparison-v1"
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Revision = Annotated[int, Field(ge=1, le=13)]
Decision = Literal["accepted", "changes_requested"]
Outcome = Literal["matches_prediction", "differs_from_prediction", "conflicting", "incomplete"]


def _one_line(value: str) -> str:
    if not value.isprintable() or value != value.strip():
        raise ValueError("use one printable line without surrounding whitespace")
    return value


Label = Annotated[str, Field(min_length=1, max_length=512), AfterValidator(_one_line)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CampaignKey(Record):
    owner: Key
    project: Key
    campaign: Key


class SourceSpec(Record):
    id: Key
    origin: Label  # Inert provenance label, never opened or resolved by the server.
    sha256: Digest


class Hypothesis(Record):
    field: Key
    predicted: Label


class Plan(Record):
    question: Label
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=8)
    sources: list[SourceSpec] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def distinct_ids(self) -> Self:
        if len({s.id for s in self.sources}) != len(self.sources):
            raise ValueError("duplicate source id")
        if len({s.sha256 for s in self.sources}) != len(self.sources):
            raise ValueError("duplicate source content in baseline")
        if len({h.field for h in self.hypotheses}) != len(self.hypotheses):
            raise ValueError("duplicate hypothesis field")
        return self


class SourceText(Record):
    text: str = Field(min_length=1, max_length=MAX_SOURCE_BYTES)

    @model_validator(mode="after")
    def bounded_text(self) -> Self:
        if len(self.text.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise ValueError("source exceeds UTF-8 byte limit")
        normalized = self.text.replace("\r\n", "\n")
        if not normalized.strip() or any(not (c.isprintable() or c in "\n\t") for c in normalized):
            raise ValueError("use printable UTF-8 text with LF or CRLF line endings")
        if len(normalized.splitlines()) > 256 or any(
            len(line) > 1024 for line in normalized.splitlines()
        ):
            raise ValueError("source exceeds 256 lines or 1024 characters per line")
        return self

    def digest(self) -> str:
        return sha256(self.text.encode("utf-8")).hexdigest()


class Citation(Record):
    source: Key
    line: int = Field(ge=1, le=256)
    quote: str
    value: str


class Finding(Record):
    field: Key
    predicted: Label
    result: Outcome
    citations: list[Citation]
    missing_sources: list[Key]
    missing_field: list[Key]


class Snapshot(Record):
    protocol: Literal["gaia-field-comparison-v1"] = PROTOCOL
    key: CampaignKey
    revision: Revision
    baseline_sha256: Digest
    attached: list[Key]
    findings: list[Finding]


class Review(Record):
    reviewer: Key
    decision: Decision
    note: Label


class RecordedReview(Review):
    recorded_at: Label
    reviewed_snapshot_sha256: Digest


class Report(Record):
    baseline: Plan
    snapshot: Snapshot
    snapshot_sha256: Digest
    evidence: dict[Key, SourceText]
    submitted_at: Label
    review: RecordedReview | None
