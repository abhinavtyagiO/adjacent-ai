"""Resolve, validate and stage only the customer-approved final render."""

import hashlib
from tempfile import TemporaryFile
from uuid import UUID, uuid4

from app.config import get_settings
from app.creative.engine.models import CreativePlanRevision, CreativeRun
from app.creative.engine.retrieval import check_live
from app.creative.engine.service import RunService
from app.errors import DomainError
from app.media_library.storage import media_storage
from app.video.layered import pinned_media, require_approval
from app.video.models import MediaAsset, RenderJob, VideoArtifact, VideoSpec
from app.video.s3 import S3Storage, s3_client


def blocked(message):
    return DomainError("REEL_INELIGIBLE", message, 422)


def resolve_release(db, brand, render_id, *, lock=False, paid=False):
    s = get_settings()
    job = db.get(RenderJob, render_id)
    spec = db.get(VideoSpec, job.spec_id) if job else None
    if not spec or spec.schema_version != 2:
        raise blocked("This render has no verifiable commercial release record.")
    revision = db.get(CreativePlanRevision, (spec.plan_id, spec.plan_revision))
    run = db.get(CreativeRun, revision.run_id) if revision else None
    workspace = str(s.creative_workspace_id) if s.creative_workspace_id else None
    if not run or run.brand_id != brand or run.inputs.get("workspace_id") != workspace:
        raise DomainError("RENDER_UNAVAILABLE", "This render is outside this brand.", 404)
    if run.inputs.get("intended_use") != "COMMERCIAL":
        raise blocked("Render a commercially approved version before posting this video.")
    if (revision.feedback or {}).get("status") == "DISCARDED":
        raise blocked("This creative revision was discarded.")
    RunService(db, s).current(run, lock=lock)
    require_approval(run, revision)

    artifact = db.get(VideoArtifact, render_id)
    if job.status != "SUCCEEDED" or not artifact:
        raise blocked("Wait for the exact video to finish rendering.")
    metadata = artifact.metadata_json
    media = metadata.get("media") or {}
    digest = metadata.get("sha256")
    if (
        metadata.get("reel_export") is not True
        or metadata.get("validated") is not True
        or metadata.get("decoded") is not True
        or not isinstance(digest, str)
        or len(digest) != 64
        or media.get("extension") != "mp4"
        or media.get("codec") != "h264"
        or (media.get("width"), media.get("height"), media.get("frame_rate")) != (1080, 1920, 30)
        or media.get("audio_codecs") not in ([], ["aac"])
        or not 3 <= (media.get("duration_seconds") or 0) <= 60
        or not 0 < (media.get("file_bytes") or 0) <= 256 * 1024 * 1024
        or media["file_bytes"] * 8 / media["duration_seconds"] > 25_000_000
    ):
        raise blocked("Render a validated vertical H.264 MP4 at least three seconds long.")
    sources = pinned_media(db, revision)
    used_files = {
        layer["file"]["key"]
        for layer in job.inputs.get("visual_layers", []) + job.inputs.get("audio_layers", [])
    }
    if not sources or not used_files or used_files != {x.selection["file"]["key"] for x in sources}:
        raise blocked("The rendered media cannot be matched to its licensed sources.")
    audio_files = {
        layer["file"]["key"]: layer["role"] for layer in job.inputs.get("audio_layers", [])
    }
    for source in sources:
        check_live(db, run, source.selection, lock=lock)
        grants = db.get(MediaAsset, UUID(source.selection["asset_id"])).permissions
        audio = audio_files.get(source.selection["file"]["key"])
        if audio and (
            grants.get("commercial_audio") is not True
            or audio != "MUSIC"
            and grants.get("commercial_dialogue") is not True
        ):
            raise blocked("An audio track lacks commercial publication rights.")
        channels = {
            x.casefold().replace("-", "_").replace(" ", "_") for x in grants.get("channels", [])
        }
        if paid:
            if "meta_ads" not in channels or grants.get("territories") or grants.get("valid_until"):
                raise blocked(
                    "A source license does not explicitly cover unrestricted Meta advertising."
                )
            continue
        if (
            grants.get("territories")
            or grants.get("valid_until")
            or (
                channels
                and not channels.intersection({"instagram", "instagram_reels", "instagram_organic"})
            )
        ):
            raise blocked("A source license does not cover ongoing organic Instagram publication.")
    return {
        "spec_id": str(spec.id),
        "spec_revision": job.spec_revision,
        "plan_id": str(spec.plan_id),
        "plan_revision": spec.plan_revision,
        "sha256": digest,
        "file_bytes": media["file_bytes"],
        "output_key": artifact.output_key,
    }, (revision.payload.get("plan") or {}).get("hook", "")


def delivery_ready(settings):
    return bool(
        settings.media_s3_bucket and settings.media_s3_region and settings.media_s3_bucket_owner
    )


def stage_reel(release, publication_id, settings):
    """Copy verified output bytes to a new private, short-lived delivery object."""
    if not delivery_ready(settings):
        raise DomainError("REEL_STORAGE_REQUIRED", "Configure the private S3 delivery bucket.", 503)
    client = s3_client(settings.media_s3_region)
    storage = S3Storage(client, settings.media_s3_bucket, settings.media_s3_bucket_owner)
    key = f"reel-delivery/{publication_id}/{uuid4()}.mp4"
    digest = hashlib.sha256()
    size = 0
    with TemporaryFile() as temp:
        for block in media_storage(settings).stream(release["output_key"]):
            size += len(block)
            if size > release["file_bytes"]:
                raise blocked("The rendered bytes changed after approval.")
            digest.update(block)
            temp.write(block)
        if size != release["file_bytes"] or digest.hexdigest() != release["sha256"]:
            raise blocked("The rendered bytes changed after approval.")
        temp.seek(0)
        version = storage.write(
            key, temp, digest=release["sha256"], size=size, content_type="video/mp4"
        )
    params = {"Bucket": settings.media_s3_bucket, "Key": key}
    if version:
        params["VersionId"] = version
    return client.generate_presigned_url("get_object", Params=params, ExpiresIn=1800)
