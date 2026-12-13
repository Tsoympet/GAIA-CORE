"""Public types for the workspace project graph. References are inert operator text."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from gaia.research.models import CampaignKey, Digest, Revision

Kind = Literal["requirement", "decision", "evidence"]
Relation = Literal["addresses", "supports"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class ProjectModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Content(ProjectModel):
    title: Title
    description: str = Field(default="", max_length=8000)


class Requirement(_Content):
    kind: Literal["requirement"]
    acceptance: Text


class Decision(_Content):
    kind: Literal["decision"]
    rationale: Text


class Evidence(_Content):
    kind: Literal["evidence"]
    source: Text


Content = Annotated[Requirement | Decision | Evidence, Field(discriminator="kind")]


class CreateRecord(ProjectModel):
    operation_id: UUID
    content: Content


class ReviseRecord(CreateRecord):
    expected_revision: int = Field(strict=True, ge=1)


class ProjectRecord(ProjectModel):
    workspace_id: str
    record_id: UUID
    revision: int
    content: Content
    created_at: datetime
    updated_at: datetime


class CreateLink(ProjectModel):
    source_id: UUID
    target_id: UUID
    relation: Relation


class ProjectLink(CreateLink):
    created_at: datetime


class RecordDetail(ProjectModel):
    record: ProjectRecord
    links: list[ProjectLink]


class PinReport(CampaignKey):
    """Coordinates only. No findings, source text or workspace descriptor is accepted."""

    evidence_revision: int = Field(strict=True, ge=1, le=2**63 - 1)
    revision: Revision = Field(strict=True)
    snapshot_sha256: Digest

    def campaign_key(self) -> CampaignKey:
        return CampaignKey(owner=self.owner, project=self.project, campaign=self.campaign)


class ReportPin(PinReport):
    pin_id: UUID
    workspace_id: str
    record_id: UUID
    created_at: datetime


class Change(ProjectModel):
    sequence: int
    action: Literal["created", "revised", "linked"]
    at: datetime
    record: ProjectRecord | None = None
    link: ProjectLink | None = None
