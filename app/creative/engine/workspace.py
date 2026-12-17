"""Customer-facing views of saved runs, plans and private playback."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from app.api.read_models import RenderStatus
from app.creative.engine.models import CreativePlanRevision
from app.creative.engine.retrieval import check_live
from app.creative.engine.schemas import Plan, Role, Use
from app.creative.engine.service import replace_slots
from app.creative.engine.validation import private_render_block, validate_plan
from app.errors import DomainError
from app.video.layered import check_v2_access
from app.video.models import RenderJob, VideoArtifact, VideoSpec

WORKSPACE_ENGINE = "workspace-creative-engine"


class RunSummary(BaseModel):
    id: UUID
    brand_id: UUID
    campaign_id: UUID | None
    entry_point: Literal["ONBOARDING", "CAMPAIGN"]
    brand_revision: int
    brief_revision: int | None
    status: Literal["PENDING", "RUNNING", "FINISHED"]
    stage: str
    outcome: str | None
    intended_use: Use
    created_at: datetime
    finished_at: datetime | None


class RunReceipt(RunSummary):
    poll_url: str
    error: dict | None


class PlanReceipt(BaseModel):
    plan_id: UUID
    revision: int


class RenderReceipt(BaseModel):
    id: UUID


class Playback(BaseModel):
    play_url: str
    download_url: str
    preview_url: str


class WorkspaceRender(RenderReceipt):
    plan_id: UUID
    plan_revision: int
    status: RenderStatus
    created_at: datetime
    playback: Playback | None


class Caption(BaseModel):
    beat_index: int
    text: str


class MediaChoice(BaseModel):
    ref: str
    thumbnail_url: str | None


class PlanMedia(BaseModel):
    role: Role
    selected: MediaChoice
    alternatives: list[MediaChoice]


class WorkspacePlan(PlanReceipt):
    state: str
    approved: bool
    needs_claim_review: bool
    can_render_without_review: bool
    recommendation_status: Literal["GENERATED", "SAVED", "DISCARDED", "REGENERATED"] | None
    can_edit: bool
    purpose: str
    audience: str
    duration_seconds: float
    hook: str
    payoff: str
    captions: list[Caption]
    caption_y: float
    has_sound: bool
    media: list[PlanMedia]


class WorkspaceRun(RunSummary):
    current: bool
    plans: list[WorkspacePlan]
    renders: list[WorkspaceRender]


def run_renders(session, run_id):
    """Return all versions using the exact saved plan revision for each video."""
    return session.execute(
        select(RenderJob, VideoSpec, VideoArtifact.id)
        .join(VideoSpec, RenderJob.spec_id == VideoSpec.id)
        .join(
            CreativePlanRevision,
            (VideoSpec.plan_id == CreativePlanRevision.plan_id)
            & (VideoSpec.plan_revision == CreativePlanRevision.revision),
        )
        .outerjoin(VideoArtifact, VideoArtifact.id == RenderJob.id)
        .where(CreativePlanRevision.run_id == run_id)
        .order_by(RenderJob.created_at.desc(), RenderJob.id.desc())
    )


def playback(session, job, spec, artifact_id):
    """Hide playback links when the pinned source permission has changed."""
    if not artifact_id or job.status != "SUCCEEDED":
        return None
    if spec.schema_version == 2:
        try:
            check_v2_access(session, spec)
        except DomainError:
            return None
    base = f"/v1/renders/{job.id}"
    return Playback(
        play_url=f"{base}/video",
        download_url=f"{base}/video?download=true",
        preview_url=f"{base}/preview",
    )


def eligible_thumbnail(session, run, ref):
    """Resolve a run-specific alias without returning its storage address."""
    item = (run.catalogue or {}).get(ref)
    if item and item.get("preview", True):
        for mode in item.get("modes", []):
            try:
                return check_live(session, run, {**item, "mode": mode}).thumbnail_key
            except DomainError:
                continue
    return None


def media_choices(session, run, plan, allow_edit, thumbnails):
    """Offer a few compatible saved replacements per layer using the existing validator."""
    catalogue = run.catalogue or {}

    def choice(ref):
        if ref not in thumbnails:
            thumbnails[ref] = eligible_thumbnail(session, run, ref)
        return MediaChoice(
            ref=ref,
            thumbnail_url=(
                f"/v1/creative-runs/{run.id}/media/{ref}/thumbnail" if thumbnails[ref] else None
            ),
        )

    def alternatives(slot):
        if not allow_edit or slot.role == "MUSIC":
            return []
        options = []
        for ref, item in catalogue.items():
            if ref == slot.ref or "MUTE" not in item.get("modes", []):
                continue
            candidate = plan.model_dump(mode="json")
            try:
                replace_slots(candidate, {slot.role: ref}, catalogue)
                flags = validate_plan(Plan.model_validate(candidate), run.research, catalogue)
                if any(flag["severity"] == "BLOCK" for flag in flags):
                    continue
                check_live(session, run, {**item, "mode": "MUTE"})
            except (DomainError, ValidationError):
                continue
            options.append(choice(ref))
            if len(options) == 4:
                break
        return options

    return [
        PlanMedia(role=slot.role, selected=choice(slot.ref), alternatives=alternatives(slot))
        for slot in plan.slots
    ]


def plans_for_review(session, run, current, jobs):
    """Return the latest reviewable plans and any prior rendered revisions."""
    rows = list(
        session.scalars(
            select(CreativePlanRevision)
            .where(CreativePlanRevision.run_id == run.id)
            .order_by(CreativePlanRevision.candidate_key, CreativePlanRevision.revision.desc())
        )
    )
    latest = {}
    rendered = {(spec.plan_id, spec.plan_revision) for _, spec, _ in jobs}
    completed = {
        (spec.plan_id, spec.plan_revision)
        for job, spec, artifact in jobs
        if job.status == "SUCCEEDED" and artifact
    }
    thumbnails = {}
    for row in rows:
        latest.setdefault(row.plan_id, row.revision)
        state = row.decision["state"]
        key = (row.plan_id, row.revision)
        if (
            state == "REJECTED"
            and key not in rendered
            or (row.revision != latest[row.plan_id] and (row.plan_id, row.revision) not in rendered)
        ):
            continue
        plan = Plan.model_validate(row.payload["plan"])
        private = run.inputs["intended_use"] == "PRIVATE_DRAFT"
        can_render = (
            private
            and private_render_block(
                plan, row.decision.get("evaluation"), row.decision["flags"], run.research
            )
            is None
        )
        recommendation = None
        if private and run.entry_point == "ONBOARDING" and key in completed:
            recommendation = (
                row.feedback["status"]
                if row.feedback
                else "REGENERATED"
                if row.revision > 1 or run.parent_id
                else "GENERATED"
            )
        editable = (
            current
            and run.status == "FINISHED"
            and row.revision == latest[row.plan_id]
            and (state in {"SELECTED", "NEEDS_REVIEW"} or (can_render and key in rendered))
            and recommendation != "DISCARDED"
        )
        yield WorkspacePlan(
            plan_id=row.plan_id,
            revision=row.revision,
            state=state,
            approved=bool(row.approval),
            needs_claim_review=not can_render
            and (state == "NEEDS_REVIEW" or bool(row.decision.get("flags"))),
            can_render_without_review=can_render,
            recommendation_status=recommendation,
            can_edit=editable,
            purpose=plan.purpose,
            audience=plan.audience,
            duration_seconds=plan.duration_ms / 1000,
            hook=plan.hook,
            payoff=plan.payoff,
            captions=[
                Caption(beat_index=index, text=beat.caption)
                for index, beat in enumerate(plan.beats)
                if beat.caption
            ],
            caption_y=row.payload.get("caption_y", 0.25),
            has_sound=any(
                slot.audio in {"ORIGINAL", "DIALOGUE"} or slot.role == "MUSIC"
                for slot in plan.slots
            ),
            media=media_choices(session, run, plan, editable, thumbnails),
        )
