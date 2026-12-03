"""Operator-only review and evidence export using the existing revision services."""

import json
import shutil
from pathlib import Path

from sqlalchemy import select

from app.errors import DomainError
from app.media_library.intake import library_for
from app.media_library.models import MediaLibrary, MediaObject
from app.media_library.search import MomentAccess
from app.media_understanding.models import UnderstandingJob
from app.media_understanding.service import UnderstandingService, frame_key
from app.transcription.models import MediaAnalysis
from app.video.models import MediaAsset


def operator_access(session, requested):
    """Default to platform records. Include only brand libraries the operator names."""
    ids = {library_for(session).id, *requested}
    found = set(session.scalars(select(MediaLibrary.id).where(MediaLibrary.id.in_(ids))))
    if found != ids:
        raise DomainError(
            "MEDIA_LIBRARY_NOT_FOUND", "An explicitly selected library is missing", 404
        )
    return MomentAccess(frozenset(ids))


def scoped_asset(session, access, asset_id):
    row = session.scalar(
        select(MediaAsset).where(
            MediaAsset.library_id.in_(access.library_ids), MediaAsset.id == asset_id
        )
    )
    if row is None:
        raise DomainError(
            "MEDIA_NOT_FOUND", "The asset is unavailable in the selected libraries", 404
        )
    return row


def asset_record(asset):
    """Show ownership, permissions and provenance without outputting bucket keys."""
    return {
        "id": asset.id,
        "library_id": asset.library_id,
        "brand_id": asset.brand_id,
        "status": asset.status,
        "media_type": asset.media_type,
        "sha256": asset.content_hash,
        "details": asset.details,
        "permissions": asset.permissions,
        "provenance": asset.provenance,
        "created_at": asset.created_at,
    }


class Review:
    """Open a saved original, transcript and moment revision in an authorized library."""

    def __init__(self, session, settings, storage, access):
        self.session, self.storage, self.access = session, storage, access
        self.understanding = UnderstandingService(session, settings)

    def inspect(self, asset_id, *, analysis_id=None, transcript_id=None, export_dir=None):
        asset = scoped_asset(self.session, self.access, asset_id)
        result = {"asset": asset_record(asset)}
        location = self.session.get(MediaObject, asset.original_key)
        result["storage_backend"] = location.backend if location else "local"
        if asset.media_type != "VIDEO":
            if export_dir is not None:
                self.export(asset, None, None, export_dir, result)
            return result
        speech = self.understanding.transcripts
        transcripts = self.session.scalars(
            speech.query(asset)
            .order_by(MediaAnalysis.created_at.desc(), MediaAnalysis.id.desc())
            .limit(20)
        ).all()
        query = (
            select(UnderstandingJob)
            .where(
                UnderstandingJob.asset_id == asset.id,
                UnderstandingJob.source_hash == asset.content_hash,
            )
            .order_by(UnderstandingJob.created_at.desc(), UnderstandingJob.id.desc())
        )
        jobs = self.session.scalars(query.limit(20)).all()
        job = self.understanding.job(asset, analysis_id) if analysis_id else next(iter(jobs), None)
        result.update(
            transcription_jobs=[
                speech.status(asset, row).model_dump(mode="json") for row in transcripts
            ],
            audiovisual_jobs=[{"id": row.id, "status": row.status} for row in jobs],
        )
        if job is not None:
            result["analysis"] = self.understanding.status(asset, job).model_dump(mode="json")
            result["moments"] = [
                self.understanding.card_record(job, card).model_dump(mode="json")
                for card in self.understanding.cards(job)
            ]
        if transcript_id is not None:
            chosen = speech.find(asset, transcript_id)
            transcript = speech.transcript(asset, chosen)
        elif job is not None and job.transcript_analysis_id is not None:
            transcript = self.understanding.transcript(asset, job)
        else:
            chosen = next((row for row in transcripts if row.status == "SUCCEEDED"), None)
            transcript = speech.transcript(asset, chosen) if chosen else None
        result["transcript"] = transcript.model_dump(mode="json") if transcript else None
        if export_dir is not None:
            self.export(asset, job, result.get("analysis"), export_dir, result)
        return result

    def export(self, asset, job, status, directory: Path, record):
        """Create a new private directory with the exact original and cited evidence."""
        directory.mkdir(mode=0o700)
        files = {
            f"original.{asset.details['extension']}": asset.original_key,
            "thumbnail.jpg": asset.thumbnail_key,
        }
        if job is not None and status["frames"]:
            visual = self.understanding.visual(asset, job)
            files.update(
                {f"{frame['id']}.jpg": frame_key(visual, frame["id"]) for frame in status["frames"]}
            )
        for name, key in files.items():
            with self.storage.read(key) as source, (directory / name).open("xb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
        (directory / "analysis.json").write_text(
            json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8"
        )
