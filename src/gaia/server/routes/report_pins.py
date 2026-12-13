"""Cite a verified research revision without importing its sources into a workspace."""

from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from gaia.research.models import Report
from gaia.research.protocol import Conflict, render
from gaia.research.store import CampaignStore
from gaia.server.routes.projects import Store as Projects
from gaia.server.routes.research import Store as Research
from gaia.workspaces.project_models import PinReport, ReportPin

router = APIRouter(
    prefix="/workspaces/{workspace_id}/project/records/{record_id}/report-pins",
    tags=["project research citations"],
)


def _verified(reference: PinReport, research: CampaignStore) -> Report:
    # report() reproduces the snapshot, source bytes and reviewed digest in one read transaction.
    report = research.report(reference.campaign_key(), reference.revision)
    if report.snapshot_sha256 != reference.snapshot_sha256:
        raise Conflict("snapshot digest differs from the requested report")
    if report.review is None or report.review.decision != "accepted":
        raise Conflict("an accepted review of this exact report revision is required")
    return report


@router.post("")
def pin_report(
    workspace_id: str, record_id: UUID, request: PinReport, projects: Projects, research: Research
) -> ReportPin:
    _verified(request, research)
    return projects.pin_report(workspace_id, record_id, request)


@router.get("")
def list_pins(workspace_id: str, record_id: UUID, projects: Projects) -> list[ReportPin]:
    return projects.report_pins(workspace_id, record_id)


@router.get("/{pin_id}/text", response_class=PlainTextResponse)
def inspect_pin(
    workspace_id: str, record_id: UUID, pin_id: UUID, projects: Projects, research: Research
) -> str:
    pin = projects.get_report_pin(workspace_id, record_id, pin_id)
    return render(_verified(pin, research))
