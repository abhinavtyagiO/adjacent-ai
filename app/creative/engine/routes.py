"""Private routes for submission, review, revisions and rendering."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.read_models import Page
from app.api.routes import DB, authorize, extraction_binding
from app.config import get_settings
from app.creative.engine.models import CreativePlanRevision, CreativeRun, CreativeRunCall
from app.creative.engine.schemas import (
    Alias,
    Approval,
    RecommendationFeedback,
    Regenerate,
    RenderSubmission,
    RunRequest,
)
from app.creative.engine.service import RunService
from app.creative.engine.workspace import (
    WORKSPACE_ENGINE,
    PlanReceipt,
    RenderReceipt,
    RunReceipt,
    RunSummary,
    WorkspaceRender,
    WorkspaceRun,
    eligible_thumbnail,
    plans_for_review,
    playback,
    run_renders,
)
from app.creative.models import Campaign
from app.creative.service import require, view
from app.errors import DomainError
from app.models import Brand, now
from app.video.layered import enqueue_v2
from app.video.models import RenderJob, VideoSpec
from app.video.routes import job_view, object_response, private_media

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


def overview(run, *, old_invalid_plan=False):
    return {
        "id": run.id,
        "brand_id": run.brand_id,
        "campaign_id": run.campaign_id,
        "entry_point": run.entry_point,
        "brand_revision": run.brand_revision,
        "brief_revision": run.brief_revision,
        "status": run.status,
        "stage": run.stage,
        "outcome": "PLAN_VALIDATION_FAILED" if old_invalid_plan else run.outcome,
        "intended_use": run.inputs["intended_use"],
        "error": run.error,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "poll_url": f"/v1/creative-runs/{run.id}",
    }


def old_invalid_plans(session, runs):
    """Clarify historical workspace outcomes without editing saved benchmark records."""
    legacy_ids = [
        run.id
        for run in runs
        if run.outcome == "NO_CREATIVE_FIT" and "planner_no_fit" in run.diagnostics
    ]
    if not legacy_ids:
        return set()
    return set(
        session.scalars(
            select(CreativePlanRevision.run_id)
            .where(
                CreativePlanRevision.run_id.in_(legacy_ids),
                CreativePlanRevision.decision["state"].astext == "REJECTED",
            )
            .distinct()
        )
    )


def submit(session, request, **scope):
    settings = get_settings()
    binding = extraction_binding(request, marketing_only=True) if request.inference_requests else {}
    run = RunService(session, settings).submit(request, binding, **scope)
    require_workspace(run, settings)
    session.commit()
    return overview(run)


@router.post(
    "/brands/{brand_id}/recommendation-runs",
    status_code=202,
    response_model=RunReceipt,
    tags=[WORKSPACE_ENGINE],
)
def run_recommendations(brand_id: UUID, request: RunRequest, session: DB):
    """Queue an explicit recommendation run against a confirmed profile."""
    return submit(session, request, brand_id=brand_id)


@router.post(
    "/campaigns/{campaign_id}/creative-runs",
    status_code=202,
    response_model=RunReceipt,
    tags=[WORKSPACE_ENGINE],
)
def run_campaign(campaign_id: UUID, request: RunRequest, session: DB):
    """Queue a run against the customer's exact campaign brief revision."""
    return submit(session, request, campaign_id=campaign_id)


def run_list(session, filters, limit, offset):
    settings = get_settings()
    workspace = str(settings.creative_workspace_id) if settings.creative_workspace_id else None
    column = CreativeRun.inputs["workspace_id"].astext
    rows = list(
        session.scalars(
            select(CreativeRun)
            .where(
                *filters,
                CreativeRun.inputs["hook_selection"].astext.is_(None),
                column.is_(None) if workspace is None else column == workspace,
            )
            .order_by(CreativeRun.created_at.desc(), CreativeRun.id)
            .offset(offset)
            .limit(limit)
        )
    )
    invalid = old_invalid_plans(session, rows)
    return {
        "items": [overview(run, old_invalid_plan=run.id in invalid) for run in rows],
        "limit": limit,
        "offset": offset,
    }


@router.get(
    "/brands/{brand_id}/recommendation-runs",
    response_model=Page[RunReceipt],
    tags=[WORKSPACE_ENGINE],
)
def recommendations(
    brand_id: UUID,
    session: DB,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Discover automatic and explicit brand recommendations for review."""
    require(session, Brand, brand_id)
    return run_list(
        session,
        (CreativeRun.brand_id == brand_id, CreativeRun.campaign_id.is_(None)),
        limit,
        offset,
    )


@router.get(
    "/campaigns/{campaign_id}/creative-runs",
    response_model=Page[RunSummary],
    tags=[WORKSPACE_ENGINE],
)
def campaign_runs(
    campaign_id: UUID,
    session: DB,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Find saved runs for this campaign across revisions of its brief."""
    require(session, Campaign, campaign_id)
    return run_list(session, (CreativeRun.campaign_id == campaign_id,), limit, offset)


@router.get(
    "/creative-runs/{run_id}/workspace", response_model=WorkspaceRun, tags=[WORKSPACE_ENGINE]
)
def workspace_run(run_id: UUID, session: DB):
    """Show progress, reviewable copy and playback without internal model data."""
    run = require(session, CreativeRun, run_id)
    settings = get_settings()
    require_workspace(run, settings)
    brand = require(session, Brand, run.brand_id)
    campaign = require(session, Campaign, run.campaign_id) if run.campaign_id else None
    current = brand.revision == run.brand_revision and (
        not campaign or campaign.revision == run.brief_revision
    )
    jobs = list(run_renders(session, run.id))
    return {
        **overview(run, old_invalid_plan=run.id in old_invalid_plans(session, [run])),
        "current": current,
        "plans": list(plans_for_review(session, run, current, jobs)),
        "renders": [
            WorkspaceRender(
                id=job.id,
                plan_id=spec.plan_id,
                plan_revision=spec.plan_revision,
                status=job.status,
                created_at=job.created_at,
                playback=playback(session, job, spec, artifact_id),
            )
            for job, spec, artifact_id in jobs
        ],
    }


@router.get("/creative-runs/{run_id}/media/{ref}/thumbnail")
def run_media_thumbnail(run_id: UUID, ref: Alias, session: DB):
    """Serve a thumbnail only while the saved run still has permission to use it."""
    run = require(session, CreativeRun, run_id)
    require_workspace(run, get_settings())
    key = eligible_thumbnail(session, run, ref)
    if not key:
        raise DomainError("NOT_FOUND", "Media preview is unavailable", 404)
    return object_response(key, "image/jpeg")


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
        "diagnostics": {
            k: v
            for k, v in run.diagnostics.items()
            if k
            not in {
                "planner_payload",
                "recovery_payload",
                "refinement_payload",
                "evaluator_payload",
                "stage_contracts",
            }
        },
    }


@router.post(
    "/creative-plans/{plan_id}/revisions/{number}/approve",
    responses={200: {"model": PlanReceipt}},
    tags=[WORKSPACE_ENGINE],
)
def approve_plan(
    plan_id: UUID, number: int, request: Approval, session: DB, receipt_only: bool = False
):
    """Record human review of the shown copy, use and media selection."""
    service = RunService(session, get_settings())
    initial = service.plan(plan_id, number)
    require_workspace(require(session, CreativeRun, initial.run_id), service.settings)
    row = service.approve(plan_id, number)
    session.commit()
    return PlanReceipt(plan_id=row.plan_id, revision=row.revision) if receipt_only else view(row)


@router.post(
    "/creative-plans/{plan_id}/revisions/{number}/renders",
    status_code=202,
    responses={202: {"model": RenderReceipt}},
    tags=[WORKSPACE_ENGINE],
)
def render_plan(
    plan_id: UUID,
    number: int,
    request: RenderSubmission,
    session: DB,
    receipt_only: bool = False,
):
    """Queue an eligible private draft or approved commercial revision without inference."""
    service = RunService(session, get_settings())
    initial = service.plan(plan_id, number)
    run = require(session, CreativeRun, initial.run_id)
    require_workspace(run, service.settings)
    service.current(run, lock=True)
    row = service.plan(plan_id, number, lock=True)
    job = enqueue_v2(session, service.settings, run, row, request.request_key)
    session.commit()
    return RenderReceipt(id=job.id) if receipt_only else job_view(job, session)


@router.patch(
    "/creative-plans/{plan_id}/revisions/{number}/feedback",
    response_model=PlanReceipt,
    tags=[WORKSPACE_ENGINE],
)
def save_recommendation_feedback(
    plan_id: UUID, number: int, request: RecommendationFeedback, session: DB
):
    """Save the customer's choice on one playable recommendation revision."""
    settings = get_settings()
    row = RunService(session, settings).plan(plan_id, number, lock=True)
    run = require(session, CreativeRun, row.run_id)
    require_workspace(run, settings)
    if run.entry_point != "ONBOARDING" or run.inputs["intended_use"] != "PRIVATE_DRAFT":
        raise DomainError("NOT_FOUND", "This is not a private recommendation", 404)
    if not any(
        spec.plan_id == plan_id
        and spec.plan_revision == number
        and playback(session, render, spec, artifact)
        for render, spec, artifact in run_renders(session, run.id)
    ):
        raise DomainError("ENGINE_VIDEO_NOT_READY", "Wait for this video to finish", 409)
    reason = (request.reason or "").strip() or None
    if (
        not row.feedback
        or row.feedback["status"] != request.status
        or row.feedback.get("reason") != reason
    ):
        row.feedback = {"status": request.status, "reason": reason, "at": now().isoformat()}
    session.commit()
    return PlanReceipt(plan_id=plan_id, revision=number)


@router.post(
    "/creative-plans/{plan_id}/revisions",
    status_code=201,
    responses={201: {"model": PlanReceipt}},
    tags=[WORKSPACE_ENGINE],
)
def revise_plan(plan_id: UUID, request: Regenerate, session: DB, receipt_only: bool = False):
    """Edit a caption, its placement or a retrieved asset as a new revision."""
    service = RunService(session, get_settings())
    initial = service.plan(plan_id, request.expected_revision)
    require_workspace(require(session, CreativeRun, initial.run_id), service.settings)
    row = service.regenerate(plan_id, request)
    session.commit()
    return PlanReceipt(plan_id=row.plan_id, revision=row.revision) if receipt_only else view(row)
