"""Compile and authorize VideoSpec v2 with pinned media, timing and approved copy."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_serializer
from sqlalchemy import select

from app.config import get_settings
from app.creative.engine.models import CreativePlanMedia, CreativePlanRevision, CreativeRun
from app.creative.engine.retrieval import check_live
from app.creative.engine.schemas import Format, Plan, Range
from app.creative.engine.validation import (
    end_frame,
    private_render_block,
    start_frame,
    validate_plan,
)
from app.creative.schemas import MIN_VIDEO_SECONDS
from app.creative.service import require
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.models import Profile, now
from app.schemas import Schema
from app.video.models import RenderJob, VideoSpec


class FileReference(Schema):
    """Exact original data resolved from the private object catalogue."""

    key: str
    version_id: str | None
    sha256: str
    extension: Literal["mp4", "mov", "webm", "jpg", "png", "webp"]
    bytes: int
    location_digest: str


class VisualLayer(Schema):
    role: Literal["BACKGROUND", "PICTURE", "FOREGROUND"]
    file: FileReference
    source: Range | None
    start_frame: int
    end_frame: int
    fit: Literal["contain", "cover"]
    keyed: bool


class AudioLayer(Schema):
    role: Literal["ORIGINAL", "MUSIC"]
    file: FileReference
    source: Range
    start_frame: int
    end_frame: int
    source_duration_ms: int
    stream_index: int | None
    gain: float


class HookStyle(Schema):
    x: float | None = Field(None, ge=0, le=1)
    scale: float | None = Field(None, ge=0.45, le=2)

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        return {k: v for k, v in handler(self).items() if v is not None}

    theme: Literal["white", "black", "yellow"] = "white"
    size: Literal[48, 54, 61] = 61
    align: Literal["left", "center", "right"] = "center"


class TextCue(Schema):
    style: HookStyle | None = None
    text: str
    start_frame: int
    end_frame: int
    y: float
    segment_id: int | None = None
    transcript_revision: int | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        # Previously frozen specs compare by value and omit unstyled cue fields.
        data = handler(self)
        if self.style is None:
            data.pop("style", None)
        return data


class VideoPlanV2(Schema):
    """Frozen compiler output. Render inputs never contain model-controlled paths."""

    schema_version: Literal[2] = 2
    template_version: Literal[1] = 1
    brand_id: UUID
    campaign_id: UUID | None
    plan_id: UUID
    plan_revision: int
    format: Format
    width: Literal[1080] = 1080
    height: Literal[1920] = 1920
    fps: Literal[30] = 30
    duration_frames: int = Field(ge=30 * MIN_VIDEO_SECONDS, le=1800)
    visual_layers: list[VisualLayer] = Field(min_length=1, max_length=2)
    audio_layers: list[AudioLayer] = Field(max_length=3)
    captions: list[TextCue] = Field(min_length=1, max_length=5)
    subtitles: list[TextCue] = Field(max_length=16)


def pinned_media(session, row):
    return list(
        session.scalars(
            select(CreativePlanMedia)
            .where(
                CreativePlanMedia.plan_id == row.plan_id,
                CreativePlanMedia.revision == row.revision,
            )
            .order_by(CreativePlanMedia.asset_id, CreativePlanMedia.slot)
        )
    )


def has_private_render_authority(run, row):
    """The private-policy grant is bound to the exact immutable draft."""
    decision = row.private_render_decision or {}
    return (
        run.inputs["intended_use"] == "PRIVATE_DRAFT"
        and decision.get("use") == "PRIVATE_DRAFT"
        and decision.get("policy") == "CONFIRMED_CONTEXT_PRIVATE_RENDER_V1"
        and decision.get("payload_hash") == digest_json(row.payload)
    )


def require_approval(run, row):
    if has_private_render_authority(run, row):
        return
    signoff = row.approval or {}
    if (
        signoff.get("use") != run.inputs["intended_use"]
        or signoff.get("payload_hash") != digest_json(row.payload)
        or run.inputs["intended_use"] == "COMMERCIAL"
        and signoff.get("authority") != "WORKSPACE_OPERATOR"
    ):
        raise DomainError(
            "ENGINE_APPROVAL_REQUIRED", "Approve the exact creative revision for this use", 409
        )


def record_private_render_decision(session, run, row):
    """Assess a saved revision without changing its evaluation or granting publication rights."""
    if run.inputs["intended_use"] != "PRIVATE_DRAFT":
        return
    assessment = row.decision.get("evaluation")
    if assessment is None and row.approval:
        # Preserve the explicit review path for customer-edited copy and legacy drafts.
        return
    if run.campaign_id is None:
        profile = session.get(Profile, run.brand_id)
        if profile is None or profile.status != "CONFIRMED":
            raise DomainError("ENGINE_PROFILE_REQUIRED", "Confirm the brand profile", 409)
    code = private_render_block(
        Plan.model_validate(row.payload["plan"]), assessment, row.decision["flags"], run.research
    )
    if code:
        raise DomainError(code, "The saved draft is not eligible for private rendering", 422)
    if not has_private_render_authority(run, row):
        row.private_render_decision = {
            "use": "PRIVATE_DRAFT",
            "policy": "CONFIRMED_CONTEXT_PRIVATE_RENDER_V1",
            "brand_revision": run.brand_revision,
            "payload_hash": digest_json(row.payload),
            "copy_grounding": assessment["copy_grounding"],
            "advisory_flags": [flag["code"] for flag in row.decision["flags"]],
            "at": now().isoformat(),
        }


def compile_v2(session, settings, run, row):
    """Check rights and build a deterministic timeline against the source clocks."""
    require_approval(run, row)
    sources = pinned_media(session, row)
    plan = Plan.model_validate(row.payload["plan"])
    by_ref = {s.selection["slot"]["ref"]: s.selection for s in sources}
    flags = validate_plan(plan, run.research, by_ref)
    if any(flag["severity"] == "BLOCK" for flag in flags):
        raise DomainError(
            "ENGINE_SPEC_INVALID", "The plan cannot be compiled", 422, details={"flags": flags}
        )
    for source in sources:
        check_live(session, run, source.selection)
    byte_total = sum(item["file"]["bytes"] for item in by_ref.values())
    if byte_total > settings.creative_engine_max_staged_bytes:
        raise DomainError(
            "ENGINE_STAGING_BUDGET", "Selected originals exceed the staging allowance", 422
        )

    visual, audio, subtitles = [], [], []
    for slot in plan.slots:
        item = by_ref[slot.ref]
        file = FileReference.model_validate(item["file"])
        start, end = start_frame(slot.output.start_ms), end_frame(slot.output.end_ms)
        if slot.role != "MUSIC":
            visual.append(
                VisualLayer(
                    role=slot.role,
                    file=file,
                    source=slot.source,
                    start_frame=start,
                    end_frame=end,
                    keyed=slot.role == "FOREGROUND",
                    fit="cover"
                    if slot.role == "BACKGROUND" and plan.format != "SILENT_UGC"
                    else "contain",
                )
            )
        if slot.role == "MUSIC" or slot.audio in {"ORIGINAL", "DIALOGUE"}:
            audio.append(
                AudioLayer(
                    role="MUSIC" if slot.role == "MUSIC" else "ORIGINAL",
                    file=file,
                    source=slot.source,
                    start_frame=start,
                    end_frame=end,
                    source_duration_ms=item["duration_ms"],
                    stream_index=item.get("stream_index"),
                    gain=0.18 if slot.role == "MUSIC" else 0.8,
                )
            )
        if slot.audio in {"DIALOGUE", "SUBTITLES"}:
            for speech in item["speech"]:
                if speech["id"] not in slot.segment_ids:
                    continue
                in_ms = slot.output.start_ms + speech["start_ms"] - slot.source.start_ms
                out_ms = slot.output.start_ms + speech["end_ms"] - slot.source.start_ms
                subtitles.append(
                    TextCue(
                        text=speech["text"],
                        start_frame=max(start, end_frame(in_ms)),
                        end_frame=min(end, end_frame(out_ms)),
                        y=0.78,
                        segment_id=speech["id"],
                        transcript_revision=item["transcript_revision"],
                    )
                )
    captions = []
    for beat in plan.beats:
        if beat.caption and beat.caption_time:
            start = start_frame(beat.caption_time.start_ms)
            if captions:
                start = max(captions[-1].end_frame, start)
            captions.append(
                TextCue(
                    text=beat.caption,
                    style=row.payload.get("style")
                    if plan.format == "SILENT_UGC" and beat.role == "HOOK"
                    else None,
                    start_frame=start,
                    end_frame=end_frame(beat.caption_time.end_ms),
                    y=row.payload.get("payoff_y", 0.2)
                    if plan.format == "SILENT_UGC" and beat.role == "PAYOFF"
                    else row.payload.get("caption_y", 0.25),
                )
            )
    subtitles.sort(key=lambda cue: cue.start_frame)
    for cues in (captions, subtitles):
        if any(a.end_frame > b.start_frame for a, b in zip(cues, cues[1:], strict=False)):
            raise DomainError("ENGINE_TEXT_OVERLAP", "Text cues overlap on one track", 422)
    if any(
        abs(caption.y - subtitle.y) < 0.16
        and caption.start_frame < subtitle.end_frame
        and subtitle.start_frame < caption.end_frame
        for caption in captions
        for subtitle in subtitles
    ):
        raise DomainError("ENGINE_TEXT_OVERLAP", "Marketing captions cover dialogue subtitles", 422)
    return VideoPlanV2(
        brand_id=run.brand_id,
        campaign_id=run.campaign_id,
        plan_id=row.plan_id,
        plan_revision=row.revision,
        format=plan.format,
        duration_frames=end_frame(plan.duration_ms),
        visual_layers=visual,
        audio_layers=audio,
        captions=captions,
        subtitles=subtitles,
    )


def enqueue_v2(session, settings, run, row, request_key):
    """Queue the immutable plan once per request key. Caller holds the plan lock."""
    spec = session.scalar(
        select(VideoSpec)
        .where(
            VideoSpec.plan_id == row.plan_id,
            VideoSpec.plan_revision == row.revision,
        )
        .with_for_update()
    )
    if spec:
        existing = session.scalar(
            select(RenderJob).where(
                RenderJob.spec_id == spec.id,
                RenderJob.request_key == request_key,
            )
        )
        if existing:
            check_v2_access(session, spec)
            return existing
        active = session.scalar(
            select(RenderJob).where(
                RenderJob.spec_id == spec.id,
                RenderJob.status.in_(("PENDING", "RUNNING")),
            )
        )
        if active:
            raise DomainError(
                "ENGINE_RENDER_ACTIVE", "A render is already running for this revision", 409
            )
    if row.feedback and row.feedback["status"] == "DISCARDED":
        raise DomainError("ENGINE_DRAFT_DISCARDED", "This recommendation was discarded", 409)
    record_private_render_decision(session, run, row)
    plan = compile_v2(session, settings, run, row)
    if not spec:
        spec = VideoSpec(
            schema_version=2,
            plan_id=row.plan_id,
            plan_revision=row.revision,
            payload=plan.model_dump(mode="json"),
        )
        session.add(spec)
        session.flush()
    if spec.payload != plan.model_dump(mode="json"):
        raise DomainError(
            "ENGINE_SPEC_CHANGED", "Create a new plan revision for these render inputs", 409
        )
    job = RenderJob(
        spec_id=spec.id, spec_revision=spec.revision, inputs=spec.payload, request_key=request_key
    )
    session.add(job)
    session.flush()
    return job


def check_v2_access(session, spec, *, for_render=False):
    """Enforce the recorded grant on every render or playback of a v2 artifact."""
    from app.creative.engine.service import RunService

    row = session.get(
        CreativePlanRevision, (spec.plan_id, spec.plan_revision), populate_existing=True
    )
    if row is None:
        raise DomainError("NOT_FOUND", "The video plan was removed", 404)
    run = require(session, CreativeRun, row.run_id)
    require_approval(run, row)
    workspace = get_settings().creative_workspace_id
    if not for_render and run.inputs.get("workspace_id") != (str(workspace) if workspace else None):
        raise DomainError("NOT_FOUND", "The video is outside this workspace", 404)
    if for_render:
        RunService(session, None).current(run)
    sources = pinned_media(session, row)
    if not sources:
        raise DomainError("ENGINE_MEDIA_MISSING", "Selected sources are unavailable", 409)
    for source in sources:
        check_live(session, run, source.selection, lock=for_render)
    return run
