"""Durable preparation queue for approved concepts. Rendering runs in the existing worker."""

import logging
import signal
import threading
import time
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select

from app.config import get_settings
from app.creative.service import require
from app.db import session_factory
from app.errors import DomainError
from app.models import now
from app.video.models import ProductionJob, RenderJob, VideoArtifact
from app.video.schemas import CaptionLayout, CreateVideoSpec, DisplayOptions, VideoPlan
from app.video.service import VideoService, compile_captions

logger = logging.getLogger(__name__)

ACTIVE = ("PENDING", "RUNNING")
RENDER_STAGES = {
    "rendering": "RENDERING",
    "validation": "VALIDATING",
    "storage": "VALIDATING",
    "finished": "VALIDATING",
}


def production_view(job, session):
    stage = job.stage
    if job.status == "RUNNING" and job.render_job_id:
        render = session.get(RenderJob, job.render_job_id)
        if render and render.status != "PENDING":
            stage = RENDER_STAGES.get(render.diagnostics.get("stage"), "RENDERING")
    handoff = job.inputs["handoff"]
    return {
        "id": job.id,
        "parent_id": job.parent_id,
        "brand_id": handoff["brand_id"],
        "campaign_id": handoff["campaign_id"],
        "concept_id": job.concept_id,
        "concept_revision": job.concept_revision,
        "status": job.status,
        "stage": stage,
        "error": job.error,
        "diagnostics": job.diagnostics,
        "video_spec_id": job.video_spec_id,
        "render_job_id": job.render_job_id,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "poll_url": f"/v1/productions/{job.id}",
    }


class ProductionService:
    """Queue one job at a time per concept and reuse identical requests."""

    def __init__(self, session, settings):
        self.session = session
        self.video = VideoService(session, settings)

    def snapshot(self, concept_id, revision):
        handoff = self.video.approved_handoff(concept_id, revision)
        copy = self.video.approved_copy(handoff)
        compile_captions(copy, handoff["brief"]["duration_seconds"] * 30)
        return jsonable_encoder(handoff)

    def save(self, handoff, mode, inputs, parent_id=None):
        concept_id = UUID(handoff["concept_id"])
        # The caller holds the concept lock, so competing API requests serialize here.
        existing = self.session.scalar(
            select(ProductionJob)
            .where(
                ProductionJob.concept_id == concept_id,
                ProductionJob.concept_revision == handoff["concept_revision"],
                ProductionJob.parent_id == parent_id,
                ProductionJob.mode == mode,
                ProductionJob.inputs["changes"] == inputs["changes"],
            )
            .order_by(ProductionJob.created_at.desc())
            .limit(1)
        )
        if existing:
            return existing
        active = self.session.scalar(
            select(ProductionJob.id).where(
                ProductionJob.concept_id == concept_id, ProductionJob.status.in_(ACTIVE)
            )
        )
        if active:
            raise DomainError("PRODUCTION_ACTIVE", "Wait for the current video job to finish", 409)
        job = ProductionJob(
            concept_id=concept_id,
            concept_revision=handoff["concept_revision"],
            parent_id=parent_id,
            mode=mode,
            inputs=inputs,
            diagnostics={"media_authorization": inputs["media_authorization"]},
        )
        self.session.add(job)
        self.session.commit()
        return job

    def create(self, concept_id, request):
        if not request.confirm_media_use:
            raise DomainError(
                "MEDIA_PERMISSION_REQUIRED",
                "Allow authorized media and licensed stock for this video",
                422,
            )
        handoff = self.snapshot(concept_id, request.expected_concept_revision)
        options = DisplayOptions(
            brand_label=handoff["review"].get("approved_brand_label"),
            cta_overlay=handoff["concept"]["cta"],
        )
        self.video.validate_overlays(handoff, options)
        return self.save(
            handoff,
            "INITIAL",
            {
                "handoff": handoff,
                "options": options.model_dump(mode="json"),
                "changes": {},
                "excluded_assets": [],
                "reuse_plan": None,
                "social_default": True,
                "media_authorization": {
                    "confirmed_at": now().isoformat(),
                    "scope": "AUTHORIZED_LIBRARY_AND_LICENSED_PIXABAY_FOR_APPROVED_CONCEPT",
                    "version": 1,
                },
            },
        )

    def regenerate(self, job_id, request):
        previous = require(self.session, ProductionJob, job_id)
        handoff = self.snapshot(previous.concept_id, previous.concept_revision)
        if handoff != previous.inputs["handoff"]:
            raise DomainError(
                "PRODUCTION_INPUTS_STALE", "Generate from the current approved concept", 409
            )
        required = "FAILED" if request.mode == "RETRY" else "SUCCEEDED"
        if previous.status != required:
            raise DomainError(
                "PRODUCTION_NOT_READY", "This action is unavailable for this video job", 409
            )
        inputs = dict(previous.inputs)
        inputs["changes"] = (
            request.changes.model_dump(mode="json", exclude_none=True) if request.changes else {}
        )
        plan = None
        render_id = request.source_render_id or previous.render_job_id
        if render_id:
            render = require(self.session, RenderJob, render_id)
            if request.source_render_id:
                if render.spec_id != previous.video_spec_id or render.status != "SUCCEEDED":
                    raise DomainError("INVALID_SOURCE_RENDER", "Choose a saved video version", 409)
                inputs["changes"]["source_render_id"] = str(render.id)
            plan = VideoPlan.model_validate(render.inputs)
            inputs["options"] = plan.model_dump(
                mode="json", include=set(DisplayOptions.model_fields)
            )
            inputs["reuse_plan"] = render.inputs
            inputs["caption_layout"] = render.inputs.get("caption_layout")
            inputs["social_default"] = False
        if request.mode == "APPEARANCE":
            if plan is None:
                raise DomainError("PRODUCTION_NOT_READY", "The previous video is unavailable", 409)
            if plan.caption_layout and "style" in inputs["changes"]:
                raise DomainError(
                    "CAPTION_EDITOR_REQUIRED", "Use the caption editor for this video", 422
                )
            inputs["options"] = {**inputs["options"], **inputs["changes"]}
        if request.mode == "ALTERNATIVE":
            if not plan or not plan.background:
                raise DomainError("NO_BACKGROUND", "This video uses product photos", 422)
            excluded = set(inputs["excluded_assets"])
            excluded.add(str(plan.background.asset_id))
            inputs["excluded_assets"] = sorted(excluded)
            inputs["reuse_plan"] = None
        return self.save(handoff, request.mode, inputs, previous.id)


class ProductionWorker:
    """Select media, compile one VideoSpec and hand a durable job to the renderer."""

    def __init__(self, factory, settings, provider=None):
        self.factory = factory
        self.settings = settings
        self.provider = provider

    def claim(self):
        with self.factory.begin() as session:
            completed = session.execute(
                select(ProductionJob, RenderJob)
                .join(RenderJob, ProductionJob.render_job_id == RenderJob.id)
                .where(
                    ProductionJob.status == "RUNNING", RenderJob.status.in_(("SUCCEEDED", "FAILED"))
                )
                .with_for_update(of=ProductionJob, skip_locked=True)
            )
            for job, render in completed:
                artifact = session.get(VideoArtifact, render.id)
                diagnostics = {**job.diagnostics, "render": render.diagnostics}
                if artifact:
                    diagnostics["validation"] = artifact.metadata_json
                if render.status == "FAILED":
                    diagnostics["failure_stage"] = RENDER_STAGES.get(
                        render.diagnostics.get("failure_stage"), "RENDERING"
                    )
                job.status = job.stage = render.status
                job.error = render.error
                job.finished_at = render.finished_at
                job.lease_token = job.lease_until = None
                job.diagnostics = diagnostics

            for job in session.scalars(
                select(ProductionJob)
                .where(
                    ProductionJob.status == "RUNNING",
                    ProductionJob.render_job_id.is_(None),
                    ProductionJob.lease_until <= now(),
                )
                .with_for_update(skip_locked=True)
            ):
                job.diagnostics = {**job.diagnostics, "failure_stage": job.stage}
                job.status = job.stage = "FAILED"
                job.finished_at = now()
                job.lease_token = job.lease_until = None
                job.error = {
                    "code": "PRODUCTION_LEASE_EXPIRED",
                    "message": "Video preparation stopped. Retry when you’re ready.",
                }

            job = session.scalar(
                select(ProductionJob)
                .where(ProductionJob.status == "PENDING")
                .order_by(ProductionJob.created_at, ProductionJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            job.status, job.stage, job.started_at = "RUNNING", "MEDIA_PLANNING", now()
            job.lease_token = uuid4()
            job.lease_until = now() + timedelta(seconds=self.settings.production_lease_seconds)
            return job.id, job.lease_token, job.inputs

    @staticmethod
    def owned(session, job_id, token):
        return session.scalar(
            select(ProductionJob)
            .where(
                ProductionJob.id == job_id,
                ProductionJob.status == "RUNNING",
                ProductionJob.lease_token == token,
                ProductionJob.lease_until > now(),
            )
            .with_for_update()
        )

    def check_inputs(self, session, inputs):
        expected = inputs["handoff"]
        current = ProductionService(session, self.settings).snapshot(
            UUID(expected["concept_id"]), expected["concept_revision"]
        )
        if current != expected:
            raise DomainError("PRODUCTION_INPUTS_STALE", "The approved concept changed", 409)

    def process_once(self):
        from app.video.automatic_media import plan_media, select_media

        claim = self.claim()
        if claim is None:
            return False
        job_id, token, inputs = claim
        handoff = inputs["handoff"]
        stage = "MEDIA_PLANNING"
        started = time.monotonic()

        def report(current, details):
            nonlocal stage
            stage = current
            with self.factory.begin() as session:
                job = self.owned(session, job_id, token)
                if job is None:
                    raise DomainError("PRODUCTION_LEASE_EXPIRED", "The video job expired", 409)
                job.stage = current
                job.diagnostics = {**job.diagnostics, **details}
            logger.info("production_stage job_id=%s stage=%s", job_id, current)

        try:
            if not inputs.get("media_authorization", {}).get("confirmed_at"):
                raise DomainError("MEDIA_PERMISSION_REQUIRED", "Media permission is required", 422)
            with self.factory.begin() as session:
                self.check_inputs(session, inputs)
            previous_plan = (
                VideoPlan.model_validate(inputs["reuse_plan"]) if inputs["reuse_plan"] else None
            )
            preparation = {}
            if previous_plan:
                template = previous_plan.template
                background = previous_plan.background.asset_id if previous_plan.background else None
                products = [scene.asset.asset_id for scene in previous_plan.products]
                preparation["selected_media"] = {
                    "background_asset_id": str(background) if background else None,
                    "product_asset_ids": [str(asset) for asset in products],
                    "rationale": "Reuse the exact assets from the earlier render.",
                    "reused": True,
                }
                preparation["acquisition_seconds"] = 0
            else:
                plan = plan_media(handoff)
                report("MEDIA_DISCOVERY", {"media_plan": plan.as_diagnostics()})
                with self.factory() as session:
                    selected = select_media(
                        session,
                        self.settings,
                        handoff,
                        plan,
                        excluded_asset_ids=tuple(
                            UUID(value) for value in inputs["excluded_assets"]
                        ),
                        report=report,
                        provider=self.provider,
                    )
                    template, background = plan.template, selected.background_asset_id
                    products = list(selected.product_asset_ids)

            preparation["media_preparation_seconds"] = round(time.monotonic() - started, 3)
            report("COMPILING", preparation)
            compiling = time.monotonic()
            with self.factory.begin() as session:
                self.check_inputs(session, inputs)
                job = self.owned(session, job_id, token)
                if job is None:
                    return True
                video = VideoService(session, self.settings)
                options = dict(inputs["options"])
                if previous_plan:
                    video.current(previous_plan)
                elif background and job.mode in {"INITIAL", "RETRY"}:
                    asset = video.asset(
                        UUID(handoff["brand_id"]), background, "VIDEO", "BACKGROUND"
                    )
                    details = asset.details.get("normalized") or asset.details
                    # Keep the whole landscape scene when object locations are unknown.
                    if details["width"] > details["height"]:
                        options["fit"] = "contain"
                spec = video.create_spec(
                    job.concept_id,
                    CreateVideoSpec(
                        **options,
                        expected_concept_revision=job.concept_revision,
                        template=template,
                        background_asset_id=background,
                        product_asset_ids=products,
                        confirm_media_use=True,  # Recorded authorization checked above.
                    ),
                    commit=False,
                    social_default=inputs.get("social_default", False),
                    layout=CaptionLayout.model_validate(inputs["caption_layout"])
                    if inputs.get("caption_layout")
                    else None,
                )
                render = video.enqueue(spec.id, spec.revision, commit=False)
                job.video_spec_id, job.render_job_id = spec.id, render.id
                job.stage, job.lease_token = "RENDER_QUEUED", None
                job.diagnostics = {
                    **job.diagnostics,
                    "compilation_seconds": round(time.monotonic() - compiling, 3),
                }
        except Exception as exc:
            error = (
                exc
                if isinstance(exc, DomainError)
                else DomainError(
                    "PRODUCTION_INTERNAL", "Video preparation failed unexpectedly. You can retry."
                )
            )
            logger.warning(
                "production_failed job_id=%s stage=%s code=%s type=%s",
                job_id,
                stage,
                error.code,
                type(exc).__name__,
            )
            with self.factory.begin() as session:
                job = self.owned(session, job_id, token)
                if job:
                    job.status = job.stage = "FAILED"
                    job.finished_at, job.lease_token, job.lease_until = now(), None, None
                    job.error = {"code": error.code, "message": error.message}
                    if error.details:
                        job.error["details"] = error.details
                    job.diagnostics = {
                        **job.diagnostics,
                        "failure_stage": stage,
                        "media_preparation_seconds": round(time.monotonic() - started, 3),
                    }
        return True


def main():
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    # Pixabay passes its credential as a query parameter.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    factory = session_factory(settings.database_url)
    worker = ProductionWorker(factory, settings)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        while not stop.is_set():
            try:
                if worker.process_once():
                    continue
            except Exception as error:
                logger.error("production_poll_failed type=%s", type(error).__name__)
            stop.wait(settings.worker_poll_seconds)
    finally:
        factory.kw["bind"].dispose()


if __name__ == "__main__":
    main()
