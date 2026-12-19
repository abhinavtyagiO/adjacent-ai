"""Index operator observations against sampled source frames without a model request."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import select

from app.media_library.intake import Intake, digest_json, sha256
from app.media_understanding.evidence import audio_context
from app.media_understanding.frames import extract_frames
from app.media_understanding.models import UnderstandingJob, VisualEvidence
from app.media_understanding.schemas import Consent, Moment
from app.media_understanding.service import moment_row
from app.models import now
from app.video.models import MediaAsset
from app.video.service import stage_original


def analysis(db, asset):
    return db.scalar(
        select(UnderstandingJob).filter_by(
            asset_id=asset.id, model="operator-ugc-v1", status="SUCCEEDED"
        )
    )


def stage_preview(intake, source, folder, annotation, end, prefix):
    output = folder / "preview.mp4"
    intake.processor.ffmpeg(
        source,
        "-ss",
        annotation.start_ms / 1000,
        "-t",
        (end - annotation.start_ms) / 1000,
        "-map",
        "0:v:0",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-an",
        "-vf",
        "scale=540:960:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        output,
        code="UGC_PREVIEW_FAILED",
    )
    return intake.storage.stage(f"{prefix}/preview.mp4", output)


def index(db, config, asset, annotation, duration, *, local=None):
    intake = Intake(db, config)
    db.get(MediaAsset, asset.id, with_for_update=True)
    if analysis(db, asset):
        return
    uid = uuid4()
    prefix = f"libraries/{asset.library_id}/visual/{uid}"
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source = folder / "original"
        if local is None:
            stage_original(intake.storage, asset, source)
        else:
            # Folder imports publish the object and evidence together at commit.
            shutil.copyfile(local, source)
            if sha256(source) != asset.content_hash:
                raise ValueError("Source changed during indexing")
        sampled = extract_frames(intake.processor, source, folder, duration)
        frames = [sample.frame.model_dump() for sample in sampled]
        end = annotation.end_ms or duration
        ids = [f["id"] for f in frames if annotation.start_ms <= f["at_ms"] < end]
        if not ids:
            raise ValueError("Widen the usable range to include a sampled frame")
        keys = [
            intake.storage.stage(f"{prefix}/{sample.frame.id}.jpg", sample.path)
            for sample in sampled
        ]
        preview = None
        if asset.permissions.get("customer_preview") and asset.purpose in (
            "UGC_FOOTAGE",
            "UGC_DEMO",
            "UGC_REFERENCE",
        ):
            preview = stage_preview(intake, source, folder, annotation, end, prefix)
            keys.append(preview)
    intake.storage.publish(db, keys)
    db.add(
        VisualEvidence(
            id=uid,
            library_id=asset.library_id,
            cache_key=digest_json(["operator-ugc-v1", str(asset.id)]),
            source_hash=asset.content_hash,
            frame_prefix=prefix,
            frames=frames,
            observations=[
                dict(
                    frame_ids=ids,
                    action=annotation.activity,
                    expression=annotation.expression or None,
                    framing=annotation.framing or "Unspecified",
                    limitations=["Operator annotation"],
                )
            ],
        )
    )
    db.flush()
    consent = Consent().model_dump()
    state, _ = audio_context(asset, None, consent)
    job = UnderstandingJob(
        asset_id=asset.id,
        source_hash=asset.content_hash,
        visual_id=uid,
        model="operator-ugc-v1",
        consent=consent,
        status="SUCCEEDED",
        moment_revision=1,
        audio_state=state,
        finished_at=now(),
        diagnostics={"ugc": annotation.model_dump(), "preview_key": preview},
    )
    db.add(job)
    db.flush()
    card = Moment(
        key="m1",
        start_ms=annotation.start_ms,
        end_ms=end,
        title=annotation.feature or annotation.activity,
        action=annotation.activity,
        expression=annotation.expression or None,
        frame_ids=ids,
        dialogue=[],
        interpretations=[annotation.emotion or "Unspecified"],
        creative_uses=annotation.contexts[:5] or ["Silent reaction or feature demonstration"],
        storytelling_mechanisms=annotation.patterns[:5] or ["Visual payoff"],
        unsuitable_contexts=["Speech-dependent stories"],
        audio_dependence="NOT_NEEDED" if state == "NO_AUDIO" else "UNKNOWN",
        audio_reason="Visual annotation only",
        composition=annotation.framing or "Unspecified",
        uncertainty=["No automated semantic verification"],
    )
    row = moment_row(job.id, 1, card, [], origin="OPERATOR")
    row.search_text += "\n" + " ".join(str(v) for v in annotation.model_dump().values() if v)
    db.add(row)
    db.flush()
