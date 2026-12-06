"""Private routes for submission, review, revisions and rendering."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.routes import DB, authorize, extraction_binding
from app.config import get_settings
from app.creative.engine.models import CreativePlanRevision, CreativeRun, CreativeRunCall
from app.creative.engine.schemas import Approval, Regenerate, RenderSubmission, RunRequest
from app.creative.engine.service import RunService
from app.creative.service import require, view
from app.errors import DomainError
from app.models import Brand
from app.video.layered import enqueue_v2
from app.video.models import RenderJob, VideoSpec
from app.video.routes import job_view, private_media

router = APIRouter(
    prefix="/v1",
    tags=["Media-aware creative"],
    dependencies=[Depends(private_media), Depends(authorize)],
)


def require_workspace(run, settings):
    """Bind this trusted single-workspace API to the configured scope."""
    workspace = str(settings.creative_workspace_id) if settings.creative_workspace_id else None
    if run.inputs.get("workspace_id") != workspace:
        raise DomainError("NOT_FOUND", "Creative run is outside this workspace", 404)


def overview(run):
    return {
        "id": run.id,
        "brand_id": run.brand_id,
        "campaign_id": run.campaign_id,
        "entry_point": run.entry_point,
        "brand_revision": run.brand_revision,
        "brief_revision": run.brief_revision,
        "status": run.status,
        "stage": run.stage,
        "outcome": run.outcome,
        "intended_use": run.inputs["intended_use"],
        "error": run.error,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "poll_url": f"/v1/creative-runs/{run.id}",
    }


def submit(session, request, **scope):
    settings = get_settings()
    binding = extraction_binding(request, marketing_only=True) if request.inference_requests else {}
    run = RunService(session, settings).submit(request, binding, **scope)
    require_workspace(run, settings)
    session.commit()
    return overview(run)


@router.post("/brands/{brand_id}/recommendation-runs", status_code=202)
def run_recommendations(brand_id: UUID, request: RunRequest, session: DB):
    """Queue an explicit recommendation run against a confirmed profile."""
    return submit(session, request, brand_id=brand_id)


@router.post("/campaigns/{campaign_id}/creative-runs", status_code=202)
def run_campaign(campaign_id: UUID, request: RunRequest, session: DB):
    """Queue a run against the customer's exact campaign brief revision."""
    return submit(session, request, campaign_id=campaign_id)


@router.get("/brands/{brand_id}/recommendation-runs")
def recommendations(
    brand_id: UUID,
    session: DB,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Discover automatic and explicit brand recommendations for review."""
    require(session, Brand, brand_id)
    settings = get_settings()
    workspace = str(settings.creative_workspace_id) if settings.creative_workspace_id else None
    column = CreativeRun.inputs["workspace_id"].astext
    rows = session.scalars(
        select(CreativeRun)
        .where(
            CreativeRun.brand_id == brand_id,
            CreativeRun.entry_point == "ONBOARDING",
            column.is_(None) if workspace is None else column == workspace,
        )
        .order_by(CreativeRun.created_at.desc(), CreativeRun.id)
        .offset(offset)
        .limit(limit)
    )
    return {"items": [overview(run) for run in rows], "limit": limit, "offset": offset}


@router.get("/creative-runs/{run_id}")
def get_run(run_id: UUID, session: DB):
    """Read decisions, revisions, call usage and links to private render output."""
    run = require(session, CreativeRun, run_id)
    require_workspace(run, get_settings())
    plans = list(
        session.scalars(
            select(CreativePlanRevision)
            .where(CreativePlanRevision.run_id == run.id)
            .order_by(CreativePlanRevision.candidate_key, CreativePlanRevision.revision)
        )
    )
    jobs = session.scalars(
        select(RenderJob)
        .join(VideoSpec, RenderJob.spec_id == VideoSpec.id)
        .join(
            CreativePlanRevision,
            (VideoSpec.plan_id == CreativePlanRevision.plan_id)
            & (VideoSpec.plan_revision == CreativePlanRevision.revision),
        )
        .where(CreativePlanRevision.run_id == run.id)
        .order_by(RenderJob.created_at)
    )
    calls = session.scalars(
        select(CreativeRunCall)
        .where(CreativeRunCall.run_id == run.id)
        .order_by(CreativeRunCall.started_at)
    )
    return {
        **overview(run),
        "target": run.inputs["target"],
        "model": run.inputs["model"],
        "plans": [view(plan) for plan in plans],
        "calls": [{k: v for k, v in view(row).items() if k != "result"} for row in calls],
        "renders": [job_view(job, session) for job in jobs],
        "diagnostics": {k: v for k, v in run.diagnostics.items() if k != "planner_payload"},
    }


@router.post("/creative-plans/{plan_id}/revisions/{number}/approve")
def approve_plan(plan_id: UUID, number: int, request: Approval, session: DB):
    """Record human review of the shown copy, use and media selection."""
    service = RunService(session, get_settings())
    initial = service.plan(plan_id, number)
    require_workspace(require(session, CreativeRun, initial.run_id), service.settings)
    row = service.approve(plan_id, number)
    session.commit()
    return view(row)


@router.post("/creative-plans/{plan_id}/revisions/{number}/renders", status_code=202)
def render_plan(plan_id: UUID, number: int, request: RenderSubmission, session: DB):
    """Compile and enqueue an approved revision without another model request."""
    service = RunService(session, get_settings())
    initial = service.plan(plan_id, number)
    run = require(session, CreativeRun, initial.run_id)
    require_workspace(run, service.settings)
    service.current(run, lock=True)
    row = service.plan(plan_id, number, lock=True)
    job = enqueue_v2(session, service.settings, run, row, request.request_key)
    session.commit()
    return job_view(job, session)


@router.post("/creative-plans/{plan_id}/revisions", status_code=201)
def revise_plan(plan_id: UUID, request: Regenerate, session: DB):
    """Edit a caption, its placement or a retrieved asset as a new revision."""
    service = RunService(session, get_settings())
    initial = service.plan(plan_id, request.expected_revision)
    require_workspace(require(session, CreativeRun, initial.run_id), service.settings)
    row = service.regenerate(plan_id, request)
    session.commit()
    return view(row)
