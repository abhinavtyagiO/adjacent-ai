"""Queue authorized analysis and expose revisioned, asset-scoped transcript records."""

from sqlalchemy import select

from app.errors import DomainError
from app.transcription.models import MachineTranscript, MediaAnalysis, TranscriptEdit
from app.transcription.schemas import (
    AnalysisRecord,
    TranscriptData,
    TranscriptionConfig,
    TranscriptRecord,
)
from app.video.models import MediaAsset

PRIVATE_GRANTS = {"audio": "PRIVATE_ANALYSIS", "dialogue": "PRIVATE_STORAGE_AND_REVIEW"}


def check_asset(asset: MediaAsset):
    """Restrict analysis to intact, reviewable video assets in the existing brand scope."""
    if (
        asset.status != "READY"
        or asset.media_type != "VIDEO"
        or asset.details.get("usage_permission") not in {"CAMPAIGN_RENDER", "PRIVATE_REFERENCE"}
    ):
        raise DomainError("MEDIA_ANALYSIS_UNAVAILABLE", "Choose an available video upload", 422)


class AnalysisService:
    """Keep the machine transcript and user corrections separate within the asset's brand."""

    def __init__(self, session, settings):
        self.session = session
        self.settings = settings

    def asset(self, brand_id, asset_id, *, lock=False):
        """Resolve the brand and asset together before accessing any dialogue."""
        query = select(MediaAsset).where(
            MediaAsset.brand_id == brand_id,
            MediaAsset.purpose != "UGC_DEMO",
            MediaAsset.id == asset_id,
        )
        row = self.session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise DomainError("MEDIA_NOT_FOUND", "Media is unavailable for this brand", 404)
        check_asset(row)
        return row

    def library_asset(self, library_id, asset_id, *, lock=False):
        """Resolve private media inside an already-authorized library."""
        query = select(MediaAsset).where(
            MediaAsset.library_id == library_id, MediaAsset.id == asset_id
        )
        row = self.session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise DomainError("MEDIA_NOT_FOUND", "Media is unavailable in this library", 404)
        check_asset(row)
        return row

    def enqueue(self, brand_id, asset_id, request):
        return self.enqueue_asset(self.asset(brand_id, asset_id), request)

    def enqueue_asset(self, asset, request, *, commit=True):
        """Reuse the newest exact request when usable, or queue one explicit new attempt."""
        asset = self.library_asset(asset.library_id, asset.id, lock=True)
        if not (request.allow_audio_analysis and request.allow_dialogue_storage) or (
            asset.brand_id is None
            and not (
                asset.permissions.get("analyze_audio") and asset.permissions.get("store_dialogue")
            )
        ):
            raise DomainError(
                "TRANSCRIPTION_PERMISSION_REQUIRED",
                "Confirm permission to analyze audio and store dialogue for private review",
                422,
            )
        s = self.settings
        config = TranscriptionConfig(
            model_name=s.transcription_model_name,
            model_revision=s.transcription_model_revision,
            device=s.transcription_device,
            compute_type=s.transcription_compute_type,
            beam_size=s.transcription_beam_size,
            vad_filter=s.transcription_vad_filter,
            word_timestamps=(
                s.transcription_word_timestamps
                if request.word_timestamps is None
                else request.word_timestamps
            ),
            language_hint=request.language_hint,
        ).model_dump(mode="json")
        query = select(MediaAnalysis).where(MediaAnalysis.asset_id == asset.id)
        active = self.session.scalar(query.where(MediaAnalysis.status.in_(("PENDING", "RUNNING"))))
        latest = active or self.session.scalar(
            query.where(
                MediaAnalysis.source_hash == asset.content_hash,
                MediaAnalysis.config == config,
                MediaAnalysis.requested_stream_index == request.stream_index,
            )
            .order_by(MediaAnalysis.created_at.desc(), MediaAnalysis.id.desc())
            .limit(1)
        )
        if latest and latest.status != "FAILED":
            if (
                latest.config != config
                or latest.requested_stream_index != request.stream_index
                or latest.source_hash != asset.content_hash
            ):
                raise DomainError(
                    "MEDIA_ANALYSIS_ACTIVE", "This video already has an active analysis", 409
                )
            if commit:
                self.session.commit()
            return latest
        row = MediaAnalysis(
            asset_id=asset.id,
            source_hash=asset.content_hash,
            config=config,
            requested_stream_index=request.stream_index,
            permissions=dict(PRIVATE_GRANTS),
        )
        self.session.add(row)
        self.session.flush()
        if commit:
            self.session.commit()
        return row

    def query(self, asset):
        """Scope all analysis queries to the resolved asset and current source version."""
        return select(MediaAnalysis).where(
            MediaAnalysis.asset_id == asset.id,
            MediaAnalysis.source_hash == asset.content_hash,
        )

    def find(self, asset, analysis_id, *, lock=False):
        """Find an analysis only through its brand-scoped parent asset."""
        query = self.query(asset).where(MediaAnalysis.id == analysis_id)
        row = self.session.scalar(query.with_for_update() if lock else query)
        if row is None or row.permissions != PRIVATE_GRANTS:
            raise DomainError(
                "MEDIA_ANALYSIS_NOT_FOUND", "Analysis is unavailable for this video", 404
            )
        return row

    def machine(self, asset, analysis):
        """Read only immutable machine data in the owning library."""
        return (
            self.session.scalar(
                select(MachineTranscript).where(
                    MachineTranscript.id == analysis.machine_id,
                    MachineTranscript.library_id == asset.library_id,
                )
            )
            if analysis.machine_id
            else None
        )

    def status(self, asset, row):
        """Return status without loading transcript text or private file keys."""
        return AnalysisRecord(
            id=row.id,
            asset_id=row.asset_id,
            source_hash=row.source_hash,
            status=row.status,
            requested_stream_index=row.requested_stream_index,
            config=row.config,
            permissions={"visual": asset.details["usage_permission"], **row.permissions},
            outcome=row.diagnostics.get("outcome"),
            audio=row.diagnostics.get("audio"),
            transcript_revision=row.transcript_revision,
            cache_hit=row.cache_hit,
            diagnostics={
                key: value
                for key, value in row.diagnostics.items()
                if key not in {"outcome", "audio"}
            },
            error=row.error,
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )

    def transcript(self, asset, row, revision=None, *, machine=None):
        """Read the machine transcript or apply one saved overlay of text corrections."""
        machine = machine or self.machine(asset, row)
        if row.status != "SUCCEEDED" or machine is None:
            raise DomainError(
                "TRANSCRIPT_NOT_READY", "This analysis has no completed transcript", 409
            )
        version = revision if revision is not None else row.transcript_revision
        data = TranscriptData.model_validate(machine.payload)
        updated_at = row.finished_at
        if version != 1:
            edit = self.session.get(TranscriptEdit, (row.id, version))
            if edit is None:
                raise DomainError(
                    "TRANSCRIPT_REVISION_NOT_FOUND", "Transcript revision not found", 404
                )
            for segment in data.segments:
                if str(segment.id) in edit.changes:
                    segment.text = edit.changes[str(segment.id)]
                    segment.origin = "USER_CORRECTED"
                    # Machine word bounds do not describe replacement text.
                    segment.words = None
            updated_at = edit.created_at
        return TranscriptRecord(
            analysis_id=row.id, revision=version, updated_at=updated_at, **data.model_dump()
        )

    def correct(self, asset, analysis_id, request, *, commit=True):
        """Save a new text-only revision. A concurrent writer must fetch the latest again."""
        row = self.find(asset, analysis_id, lock=True)
        if row.transcript_revision is None:
            raise DomainError(
                "TRANSCRIPT_NOT_READY", "This analysis has no completed transcript", 409
            )
        if request.expected_revision != row.transcript_revision:
            raise DomainError(
                "TRANSCRIPT_REVISION_CONFLICT",
                "Read the latest transcript before editing",
                409,
                details={"current_revision": row.transcript_revision},
            )
        machine = self.machine(asset, row)
        record = self.transcript(asset, row, machine=machine)
        ids = {segment.id: segment.text for segment in record.segments}
        changes = {}
        for change in request.changes:
            if change.segment_id not in ids:
                raise DomainError("TRANSCRIPT_SEGMENT_NOT_FOUND", "Unknown transcript segment", 422)
            replacement = change.text.strip()
            if replacement != ids[change.segment_id]:
                changes[str(change.segment_id)] = replacement
        if not changes:
            return record
        previous = self.session.get(TranscriptEdit, (row.id, row.transcript_revision))
        row.transcript_revision += 1
        self.session.add(
            TranscriptEdit(
                analysis_id=row.id,
                revision=row.transcript_revision,
                changes={**(previous.changes if previous else {}), **changes},
            )
        )
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return self.transcript(asset, row, machine=machine)
