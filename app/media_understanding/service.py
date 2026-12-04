"""Scope media jobs and revisions through their original asset and private brand."""

from uuid import UUID

from sqlalchemy import JSON, or_, select, text

from app.chatgpt.routes import get_chatgpt_service
from app.errors import DomainError
from app.media_library.schemas import MomentFilters
from app.media_library.search import MomentAccess, MomentRetriever
from app.media_understanding.evidence import audio_context, validate_moment
from app.media_understanding.models import MomentVersion, UnderstandingJob, VisualEvidence
from app.media_understanding.schemas import (
    EVIDENCE_VERSION,
    Moment,
    MomentRecord,
    UnderstandingRecord,
)
from app.models import now
from app.transcription.models import MediaAnalysis
from app.transcription.service import PRIVATE_GRANTS, AnalysisService
from app.video.models import MediaAsset


def duration_ms(asset):
    """Use the original upload's validated video duration."""
    return max(1, round(asset.details["duration_seconds"] * 1000))


def frame_key(visual, frame_id):
    """Private storage location derived from the brand-scoped evidence record."""
    return f"{visual.frame_prefix}/{frame_id}.jpg"


def moment_row(job_id, revision, moment, evidence, origin="MODEL"):
    """Save positive matching text and exact dialogue alongside the typed card."""
    return MomentVersion(
        analysis_id=job_id,
        revision=revision,
        key=moment.key,
        origin=origin,
        payload=moment.model_dump(mode="json"),
        dialogue_evidence=evidence,
        search_text="\n".join(
            [
                moment.title,
                moment.action,
                moment.expression or "",
                *moment.interpretations,
                *moment.creative_uses,
                *moment.storytelling_mechanisms,
                *[row["text"] for row in evidence],
            ]
        ),
    )


class UnderstandingService:
    """Manage analysis approvals, transcript bindings, corrections and per-brand search."""

    def __init__(self, session, settings):
        self.session = session
        self.settings = settings
        self.transcripts = AnalysisService(session, settings)

    def job(self, asset, job_id, *, lock=False):
        """Only return jobs bound to this asset and its current original bytes."""
        query = select(UnderstandingJob).where(
            UnderstandingJob.id == job_id,
            UnderstandingJob.asset_id == asset.id,
            UnderstandingJob.source_hash == asset.content_hash,
        )
        row = self.session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise DomainError(
                "UNDERSTANDING_NOT_FOUND", "Analysis is unavailable for this video", 404
            )
        return row

    def visual(self, asset, row):
        """Read cached evidence only inside its originating brand and source."""
        if row.visual_id is None:
            return None
        return self.session.scalar(
            select(VisualEvidence).where(
                VisualEvidence.id == row.visual_id,
                VisualEvidence.library_id == asset.library_id,
                VisualEvidence.source_hash == asset.content_hash,
            )
        )

    def transcript(self, asset, row):
        """Load the exact transcript revision pinned by the job."""
        if row.transcript_analysis_id is None:
            return None
        transcript = self.transcripts.find(asset, row.transcript_analysis_id)
        return self.transcripts.transcript(asset, transcript, row.transcript_revision)

    def stale(self, row):
        """Detect revised dialogue without re-running or changing the historical job."""
        if not row.transcript_analysis_id:
            return False
        transcript = self.session.get(MediaAnalysis, row.transcript_analysis_id)
        return not transcript or transcript.transcript_revision != row.transcript_revision

    def bind_account(self, consent):
        """Bind the selected account through the existing local consent flow, with no inference."""
        if not (
            consent["allow_plan_inference"]
            and self.settings.media_understanding_enabled
            and self.settings.llm_provider == "openai_chatgpt"
        ):
            return None
        service = get_chatgpt_service()
        selected = service.store.selected_id()
        if not selected:
            return None
        service.require_account(selected)
        return UUID(selected)

    def recovery_visual(self, asset, parent):
        """Verify a cardless platform failure can reuse the exact saved evidence."""
        if (
            asset.brand_id is not None
            or parent.import_batch_id is None
            or parent.status != "PARTIAL"
            or parent.moment_revision is not None
            or (parent.error or {}).get("code") != "MOMENT_AUDIO_UNSUPPORTED"
            or not parent.consent["allow_plan_inference"]
        ):
            raise DomainError("MOMENT_RECOVERY_UNAVAILABLE", "Choose a cardless audio failure", 409)
        self.check_platform_consent(asset, parent.consent)
        if parent.transcript_analysis_id is not None:
            speech = self.transcripts.find(asset, parent.transcript_analysis_id)
            if (
                speech.status != "SUCCEEDED"
                or speech.transcript_revision != parent.transcript_revision
            ):
                raise DomainError(
                    "MOMENT_RECOVERY_TRANSCRIPT_CHANGED",
                    "The saved transcript revision changed",
                    409,
                )
        if (
            self.session.scalar(
                select(UnderstandingJob.id)
                .where(
                    UnderstandingJob.asset_id == asset.id,
                    UnderstandingJob.source_hash == asset.content_hash,
                    UnderstandingJob.transcript_analysis_id == parent.transcript_analysis_id,
                    UnderstandingJob.transcript_revision == parent.transcript_revision,
                    UnderstandingJob.moment_revision.is_not(None),
                )
                .limit(1)
            )
            is not None
        ):
            raise DomainError(
                "MOMENT_RECOVERY_UNAVAILABLE", "This asset already has current cards", 409
            )
        visual = self.visual(asset, parent)
        if visual is None or not visual.frames or not visual.observations:
            raise DomainError(
                "VISUAL_CACHE_REQUIRED", "Recovery requires saved frames and observations", 409
            )
        return visual

    def enqueue(self, asset, request, *, parent=None, batch=None):
        """Freeze evidence, permissions and the exact dialogue revision on one pending job."""
        # Serialize pending creation and avoid holding a database transaction during model calls.
        asset = self.transcripts.library_asset(asset.library_id, asset.id, lock=True)
        consent = request.model_dump(exclude={"transcript_analysis_id"}, mode="json")
        platform = asset.brand_id is None
        recovery_visual = None
        if platform:
            if batch is None or batch.library_id != asset.library_id:
                raise DomainError(
                    "IMPORT_BATCH_REQUIRED", "Queue platform media through its batch", 403
                )
            self.check_platform_consent(asset, consent)
            if parent is not None:
                recovery_visual = self.recovery_visual(asset, parent)
                if (
                    batch.model != parent.model
                    or batch.account_id != parent.account_id
                    or request.transcript_analysis_id != parent.transcript_analysis_id
                    or consent != parent.consent
                ):
                    raise DomainError(
                        "MOMENT_RECOVERY_INPUT_CHANGED",
                        "Recovery must use the original analysis inputs",
                        409,
                    )
        transcript = None
        if request.transcript_analysis_id:
            transcript = self.transcripts.find(asset, request.transcript_analysis_id)
        elif not platform:
            transcript = self.session.scalar(
                self.transcripts_query(asset).order_by(MediaAnalysis.finished_at.desc()).limit(1)
            )
        if transcript is not None and transcript.status != "SUCCEEDED":
            raise DomainError(
                "TRANSCRIPT_NOT_READY", "Wait for the selected transcript before analyzing", 409
            )
        if platform:
            model = batch.model
            account = batch.account_id if consent["allow_plan_inference"] else None
        else:
            model = parent.model if parent else self.settings.media_understanding_model
            account = parent.account_id if parent else self.bind_account(consent)
        active = self.session.scalar(
            select(UnderstandingJob).where(
                UnderstandingJob.asset_id == asset.id,
                UnderstandingJob.status.in_(("PENDING", "RUNNING")),
            )
        )
        inputs = {
            "source_hash": asset.content_hash,
            "transcript_analysis_id": transcript.id if transcript else None,
            "transcript_revision": transcript.transcript_revision if transcript else None,
            "model": model,
            "account_id": account,
            "consent": consent,
            "parent_id": parent.id if parent else None,
        }
        if active:
            if all(getattr(active, key) == value for key, value in inputs.items()) and (
                not platform or active.import_batch_id == batch.id
            ):
                return active
            raise DomainError(
                "UNDERSTANDING_ACTIVE", "This video already has an active analysis", 409
            )
        existing = self.session.scalar(
            select(UnderstandingJob)
            .where(
                UnderstandingJob.asset_id == asset.id,
                UnderstandingJob.status == "SUCCEEDED",
                *(getattr(UnderstandingJob, key) == value for key, value in inputs.items()),
            )
            .order_by(UnderstandingJob.created_at.desc())
            .limit(1)
        )
        if existing:
            return existing
        if platform:
            self.serialize_source(asset)
        row = UnderstandingJob(
            asset_id=asset.id,
            import_batch_id=batch.id if batch else None,
            visual_id=recovery_visual.id if recovery_visual else None,
            **inputs,
        )
        self.session.add(row)
        self.session.flush()
        if platform and parent is None and consent["allow_plan_inference"]:
            self.reuse_moments(asset, row, transcript)
        return row

    @staticmethod
    def check_platform_consent(asset, consent):
        """Require acquisition-specific rights before analysis or evidence transfer."""
        permissions = asset.permissions
        if (
            not permissions.get("analyze_visual")
            or (consent["allow_frame_transfer"] and not permissions.get("transfer_frames"))
            or (consent["allow_dialogue_transfer"] and not permissions.get("transfer_dialogue"))
        ):
            raise DomainError(
                "MEDIA_ANALYSIS_PERMISSION", "This acquisition lacks analysis permission", 403
            )

    def serialize_source(self, asset):
        """Wait for duplicate bytes already being analyzed in the same library."""
        self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"understanding/{asset.library_id}/{asset.content_hash}"},
        )
        other = self.session.scalar(
            select(UnderstandingJob.id)
            .join(MediaAsset, MediaAsset.id == UnderstandingJob.asset_id)
            .where(
                MediaAsset.library_id == asset.library_id,
                UnderstandingJob.source_hash == asset.content_hash,
                UnderstandingJob.status.in_(("PENDING", "RUNNING")),
            )
            .limit(1)
        )
        if other is not None:
            raise DomainError(
                "UNDERSTANDING_ACTIVE", "The library is already analyzing these bytes", 409
            )

    def reuse_moments(self, asset, row, transcript):
        """Reuse the machine snapshot without copying another acquisition's edits."""
        if transcript is not None and transcript.transcript_revision != 1:
            return
        same_transcript = (
            UnderstandingJob.transcript_analysis_id.is_(None)
            if transcript is None
            else (
                (MediaAnalysis.machine_id == transcript.machine_id)
                & (UnderstandingJob.transcript_revision == 1)
            )
        )
        prior = self.session.scalar(
            select(UnderstandingJob)
            .join(MediaAsset, MediaAsset.id == UnderstandingJob.asset_id)
            .outerjoin(MediaAnalysis, MediaAnalysis.id == UnderstandingJob.transcript_analysis_id)
            .where(
                UnderstandingJob.id != row.id,
                MediaAsset.library_id == asset.library_id,
                UnderstandingJob.source_hash == row.source_hash,
                UnderstandingJob.model == row.model,
                UnderstandingJob.parent_id.is_(None),
                UnderstandingJob.consent == row.consent,
                UnderstandingJob.moment_revision.is_not(None),
                UnderstandingJob.status.in_(("SUCCEEDED", "PARTIAL")),
                or_(UnderstandingJob.error.is_(None), UnderstandingJob.error == JSON.NULL),
                UnderstandingJob.diagnostics["evidence_version"].as_integer() == EVIDENCE_VERSION,
                same_transcript,
            )
            .order_by(UnderstandingJob.finished_at.desc(), UnderstandingJob.id)
            .limit(1)
        )
        if prior is None:
            return
        cards = self.cards(prior, 1)
        if not cards or any(card.origin != "MODEL" for card in cards):
            return
        row.status, row.finished_at = prior.status, now()
        row.visual_id, row.audio_state, row.moment_revision = prior.visual_id, prior.audio_state, 1
        row.diagnostics = {
            "stage": "finished",
            "evidence_version": EVIDENCE_VERSION,
            "visual_ready": True,
            "frame_cache_hit": True,
            "visual_cache_hit": True,
            "moment_cache_hit": True,
            "moment_count": len(cards),
            "reused_analysis_id": str(prior.id),
            "processing_seconds": 0,
        }
        if "moment_validation" in prior.diagnostics:
            row.diagnostics = {
                **row.diagnostics,
                "moment_validation": prior.diagnostics["moment_validation"],
            }
        for card in cards:
            self.session.add(
                moment_row(row.id, 1, Moment.model_validate(card.payload), card.dialogue_evidence)
            )

    def transcripts_query(self, asset):
        """Select only completed, privately permitted transcription runs for this source."""
        return self.transcripts.query(asset).where(
            MediaAnalysis.status == "SUCCEEDED",
            MediaAnalysis.permissions == PRIVATE_GRANTS,
        )

    def refresh(self, asset, parent, request):
        """Queue a correction-only refresh against the previous model and cached visuals."""
        if not (
            parent.transcript_analysis_id
            and parent.moment_revision
            and request.allow_dialogue_transfer
            and parent.consent.get("allow_dialogue_transfer")
        ):
            raise DomainError(
                "MOMENT_REFRESH_UNAVAILABLE",
                "Choose an analysis with moments and permitted dialogue",
                409,
            )
        if not self.stale(parent):
            raise DomainError(
                "MOMENT_REFRESH_NOT_NEEDED", "The moment cards use the current transcript", 409
            )
        from app.media_understanding.schemas import UnderstandRequest

        return self.enqueue(
            asset,
            UnderstandRequest(
                **request.model_dump(), transcript_analysis_id=parent.transcript_analysis_id
            ),
            parent=parent,
        )

    def status(self, asset, row):
        """Avoid exposing account credentials, frame object keys or unscoped dialogue."""
        visual = self.visual(asset, row)
        return UnderstandingRecord.model_validate(
            {
                **{
                    name: getattr(row, name)
                    for name in UnderstandingRecord.model_fields
                    if name
                    not in {
                        "frames",
                        "observations",
                        "transcript_stale",
                    }
                },
                "frames": visual.frames if visual else [],
                "observations": visual.observations
                if visual and row.diagnostics.get("visual_ready")
                else [],
                "transcript_stale": self.stale(row),
            }
        )

    def cards(self, row, revision=None):
        """Return the chosen immutable card snapshot in source order."""
        if revision is not None and (row.moment_revision is None or revision > row.moment_revision):
            raise DomainError("MOMENT_REVISION_NOT_FOUND", "Moment revision not found", 404)
        version = revision or row.moment_revision
        if version is None:
            return []
        return list(
            self.session.scalars(
                select(MomentVersion)
                .where(
                    MomentVersion.analysis_id == row.id,
                    MomentVersion.revision == version,
                )
                .order_by(MomentVersion.key)
            )
        )

    @staticmethod
    def card_record(row, card):
        """Return the card and exact evidence text from this revision."""
        return MomentRecord(
            analysis_id=row.id,
            asset_id=row.asset_id,
            revision=card.revision,
            audio_state=row.audio_state,
            origin=card.origin,
            moment=card.payload,
            dialogue_evidence=card.dialogue_evidence,
        )

    def correct(self, asset, row, key, request):
        """Review one card under its original evidence and update the search snapshot."""
        if self.stale(row):
            raise DomainError(
                "MOMENTS_STALE", "Refresh the revised dialogue before editing a card", 409
            )
        if row.moment_revision != request.expected_revision:
            raise DomainError(
                "MOMENT_REVISION_CONFLICT", "Read the latest moment revision before editing", 409
            )
        cards = self.cards(row)
        if key != request.moment.key or not any(card.key == key for card in cards):
            raise DomainError("MOMENT_NOT_FOUND", "Choose a card from this analysis", 404)
        visual = self.visual(asset, row)
        state, speech = audio_context(asset, self.transcript(asset, row), row.consent)
        evidence = validate_moment(request.moment, visual.frames, speech, state, duration_ms(asset))
        row.moment_revision += 1
        for card in cards:
            if card.key != key:
                self.session.add(
                    moment_row(
                        row.id,
                        row.moment_revision,
                        Moment.model_validate(card.payload),
                        card.dialogue_evidence,
                        card.origin,
                    )
                )
        updated = moment_row(
            row.id, row.moment_revision, request.moment, evidence, "USER_CORRECTED"
        )
        self.session.add(updated)
        self.session.commit()
        return self.card_record(row, updated)

    def search(self, brand_id, query, limit, offset):
        """Preserve the existing private brand search API and result shape."""
        from app.media_library.models import MediaLibrary

        library_id = self.session.scalar(
            select(MediaLibrary.id).where(MediaLibrary.brand_id == brand_id)
        )
        if library_id is None:
            return []
        matches = MomentRetriever(self.session).search(
            MomentAccess(frozenset({library_id})),
            MomentFilters(q=query, limit=limit, offset=offset),
        )
        return [self.card_record(job, card) for job, card in matches]
