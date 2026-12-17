"""Internal moment retrieval with an explicit, previously authorized library scope."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Integer, cast, column, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.media_library.schemas import MomentFilters
from app.media_understanding.evidence import CONTEXT_MS
from app.media_understanding.models import MomentVersion, UnderstandingJob
from app.transcription.models import MachineTranscript, MediaAnalysis, TranscriptEdit
from app.video.models import MediaAsset

SIMPLE = literal_column("'simple'::regconfig")


@dataclass(frozen=True)
class MomentAccess:
    """Library IDs approved by the caller's access check, never an unscoped search."""

    library_ids: frozenset[UUID]


class MomentRetriever:
    """Rank the latest non-stale cards per acquisition with PostgreSQL full-text search."""

    def __init__(self, session):
        self.session = session

    def search(self, access: MomentAccess, filters: MomentFilters, *, asset_ids=None):
        if not access.library_ids or asset_ids is not None and not asset_ids:
            return []
        current = (
            select(
                UnderstandingJob.asset_id,
                UnderstandingJob.id,
                UnderstandingJob.moment_revision,
                MediaAnalysis.machine_id,
                UnderstandingJob.transcript_analysis_id,
                UnderstandingJob.transcript_revision,
            )
            .join(MediaAsset, MediaAsset.id == UnderstandingJob.asset_id)
            .outerjoin(MediaAnalysis, MediaAnalysis.id == UnderstandingJob.transcript_analysis_id)
            .where(
                MediaAsset.library_id.in_(access.library_ids),
                True if asset_ids is None else MediaAsset.id.in_(asset_ids),
                MediaAsset.status == "READY",
                MediaAsset.purpose != "UGC_DEMO",
                MediaAsset.content_hash == UnderstandingJob.source_hash,
                MediaAsset.details["usage_permission"].astext.in_(
                    ("CAMPAIGN_RENDER", "PRIVATE_REFERENCE")
                ),
                UnderstandingJob.moment_revision.is_not(None),
                or_(
                    UnderstandingJob.transcript_analysis_id.is_(None),
                    MediaAnalysis.transcript_revision == UnderstandingJob.transcript_revision,
                ),
            )
            .distinct(UnderstandingJob.asset_id)
            .order_by(
                UnderstandingJob.asset_id,
                UnderstandingJob.created_at.desc(),
                UnderstandingJob.id.desc(),
            )
            .subquery()
        )
        query = (
            select(UnderstandingJob, MomentVersion)
            .join(current, current.c.id == UnderstandingJob.id)
            .join(MediaAsset, MediaAsset.id == current.c.asset_id)
            .join(
                MomentVersion,
                (MomentVersion.analysis_id == current.c.id)
                & (MomentVersion.revision == current.c.moment_revision),
            )
        )
        predicates, rank = [], []
        if filters.q:
            tsquery = func.plainto_tsquery(SIMPLE, filters.q)
            predicates.append(MomentVersion.search_vector.op("@@")(tsquery))
            rank.append(func.ts_rank(MomentVersion.search_vector, tsquery).desc())
        payload = MomentVersion.payload
        start = cast(payload["start_ms"].astext, Integer)
        end = cast(payload["end_ms"].astext, Integer)
        if filters.dialogue or filters.language:
            query = query.join(MachineTranscript, MachineTranscript.id == current.c.machine_id)
            predicates.append(MachineTranscript.library_id == MediaAsset.library_id)
        if filters.dialogue:
            # Private text search can use stored speech even when model transfer was withheld.
            query = query.outerjoin(
                TranscriptEdit,
                (TranscriptEdit.analysis_id == current.c.transcript_analysis_id)
                & (TranscriptEdit.revision == current.c.transcript_revision),
            )
            segments = func.jsonb_array_elements(
                MachineTranscript.payload["segments"]
            ).table_valued(column("value", JSONB))
            segment = segments.c.value
            transcript_text = func.coalesce(
                TranscriptEdit.changes[segment["id"].astext].astext, segment["text"].astext
            )
            predicates.append(
                select(1)
                .select_from(segments)
                .where(
                    cast(segment["start_ms"].astext, Integer) < end + CONTEXT_MS,
                    cast(segment["end_ms"].astext, Integer) > start - CONTEXT_MS,
                    func.to_tsvector(SIMPLE, transcript_text).op("@@")(
                        func.plainto_tsquery(SIMPLE, filters.dialogue)
                    ),
                )
                .exists()
            )
        if filters.language:
            predicates.append(MachineTranscript.payload["language"].astext == filters.language)
        duration = cast(payload["end_ms"].astext, Integer) - cast(
            payload["start_ms"].astext, Integer
        )
        if filters.min_duration_ms is not None:
            predicates.append(duration >= filters.min_duration_ms)
        if filters.max_duration_ms is not None:
            predicates.append(duration <= filters.max_duration_ms)
        if filters.composition:
            predicates.append(
                func.to_tsvector(SIMPLE, payload["composition"].astext).op("@@")(
                    func.plainto_tsquery(SIMPLE, filters.composition)
                )
            )
        if filters.audio_dependence:
            predicates.append(payload["audio_dependence"].astext == filters.audio_dependence)
        if filters.analysis_status:
            predicates.append(UnderstandingJob.status == filters.analysis_status)
        if filters.permission == "PRIVATE_REFERENCE":
            predicates.append(
                MediaAsset.permissions["commercial_picture"].as_boolean().is_not(True)
            )
        elif filters.permission == "COMMERCIAL_PICTURE":
            predicates.append(MediaAsset.permissions["commercial_picture"].as_boolean().is_(True))
        elif filters.permission == "CUSTOMER_PREVIEW":
            predicates.append(MediaAsset.permissions["customer_preview"].as_boolean().is_(True))
        return self.session.execute(
            query.where(*predicates)
            .order_by(*rank, UnderstandingJob.id, MomentVersion.key)
            .limit(filters.limit)
            .offset(filters.offset)
        ).all()
