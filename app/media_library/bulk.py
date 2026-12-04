"""Durable operator batches and orchestration of the existing media workers."""

import asyncio
import logging
import time
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select

from app.chatgpt.service import ChatGPTService, local_only
from app.errors import DomainError
from app.media_library.intake import Intake, digest_json, library_for, sha256
from app.media_library.models import ImportBatch, ImportItem, MediaLibrary
from app.media_library.schemas import ImportSource
from app.media_library.storage import media_storage
from app.media_understanding.inference import VISION_MODELS
from app.media_understanding.models import UnderstandingJob
from app.media_understanding.schemas import UnderstandRequest
from app.media_understanding.service import UnderstandingService
from app.media_understanding.worker import UnderstandingWorker
from app.models import now
from app.transcription.models import MediaAnalysis
from app.transcription.schemas import AnalysisRequest
from app.transcription.service import AnalysisService
from app.transcription.worker import TranscriptionWorker

logger = logging.getLogger(__name__)
ACTIVE = ("PENDING", "RUNNING")
TERMINAL = ("SUCCEEDED", "PARTIAL", "FAILED")


def error_record(error):
    return {"code": error.code, "message": error.message}


class Batches:
    """Store approvals and expose import status without loading private evidence."""

    def __init__(self, session, settings):
        self.session, self.settings = session, settings

    def get(self, batch_id, *, lock=False):
        row = self.session.get(ImportBatch, batch_id, with_for_update=lock)
        if row is None:
            raise DomainError("IMPORT_BATCH_NOT_FOUND", "Import batch not found", 404)
        return row

    def submit(self, manifest, operator):
        """Save a manifest without reading media bytes or starting workers."""
        library = library_for(self.session)
        row, created = self.register(
            library,
            key=manifest.key,
            fingerprint=digest_json(manifest.model_dump(mode="json")),
            operator=operator,
            account_id=manifest.operator_account,
            budget=manifest.inference_requests,
            concurrency=manifest.concurrency,
        )
        if created:
            self.session.add_all(
                ImportItem(batch_id=row.id, key=source.key, request=source.model_dump(mode="json"))
                for source in manifest.items
            )
        return row

    def register(self, library, *, key, fingerprint, operator, account_id, budget, concurrency):
        """Serialize batch keys and keep the operator's request allowance immutable."""
        self.session.get(MediaLibrary, library.id, with_for_update=True)
        existing = self.session.scalar(
            select(ImportBatch).where(ImportBatch.library_id == library.id, ImportBatch.key == key)
        )
        if existing:
            if existing.manifest_hash != fingerprint:
                raise DomainError(
                    "IMPORT_MANIFEST_CONFLICT", "Use a new batch key for changed inputs", 409
                )
            return existing, False
        if budget:
            self.authorize_account(account_id)
        row = ImportBatch(
            library_id=library.id,
            key=key,
            manifest_hash=fingerprint,
            model=self.settings.media_understanding_model,
            operator=operator,
            account_id=account_id,
            request_budget=budget,
            concurrency=concurrency,
        )
        self.session.add(row)
        self.session.flush()
        return row, True

    def recovery_sources(self, batch, keys):
        """Resolve only the named cardless items and their original cached evidence."""
        rows = list(
            self.session.scalars(
                select(ImportItem)
                .where(ImportItem.batch_id == batch.id, ImportItem.key.in_(keys))
                .order_by(ImportItem.key)
            )
        )
        if (
            not keys
            or [item.key for item in rows] != sorted(keys)
            or len({item.asset_id for item in rows}) != len(rows)
        ):
            raise DomainError("MOMENT_RECOVERY_ITEMS", "Choose distinct existing items", 422)
        service = UnderstandingService(self.session, self.settings)
        sources = []
        for item in rows:
            if item.status != "PARTIAL" or not item.asset_id or not item.understanding_id:
                raise DomainError(
                    "MOMENT_RECOVERY_UNAVAILABLE", "Choose a cardless audio failure", 409
                )
            asset = service.transcripts.library_asset(batch.library_id, item.asset_id)
            job = service.job(asset, item.understanding_id)
            if job.import_batch_id != batch.id or job.account_id != batch.account_id:
                raise DomainError(
                    "MOMENT_RECOVERY_UNAVAILABLE", "Analysis belongs to another batch", 409
                )
            visual = service.recovery_visual(asset, job)
            sources.append((item, asset, job, visual))
        return sources

    def plan_moment_recovery(self, batch_id, keys):
        """Preview evidence reuse and the exact request cap without creating jobs."""
        batch = self.get(batch_id)
        sources = self.recovery_sources(batch, keys)
        return {
            "source_batch_id": batch.id,
            "model": batch.model,
            "maximum_joint_requests": len(sources),
            "items": [
                {
                    "key": item.key,
                    "asset_id": asset.id,
                    "analysis_id": job.id,
                    "visual_evidence_id": visual.id,
                    "frame_count": len(visual.frames),
                    "observation_count": len(visual.observations),
                    "transcript_id": job.transcript_analysis_id,
                    "transcript_revision": job.transcript_revision,
                }
                for item, asset, job, visual in sources
            ],
        }

    def submit_moment_recovery(self, batch_id, keys, *, key, budget, operator):
        """Queue joint-only jobs after explicit approval, leaving the original batch intact."""
        if not 1 <= budget == len(keys) <= 1000 or not 1 <= len(key.strip()) <= 120:
            raise DomainError(
                "MOMENT_RECOVERY_BUDGET",
                "Supply a new batch key and approve one request per item",
                422,
            )
        source = self.get(batch_id)
        if source.account_id is None or source.model != self.settings.media_understanding_model:
            raise DomainError(
                "MOMENT_RECOVERY_INPUT_CHANGED", "Use the original account and model", 409
            )
        library = self.session.get(MediaLibrary, source.library_id)
        batch, created = self.register(
            library,
            key=key.strip(),
            fingerprint=digest_json(
                {
                    "moment_recovery_of": str(source.id),
                    "items": sorted(keys),
                    "budget": budget,
                }
            ),
            operator=operator,
            account_id=source.account_id,
            budget=budget,
            concurrency=source.concurrency,
        )
        if created:
            service = UnderstandingService(self.session, self.settings)
            for item, asset, parent, _ in self.recovery_sources(source, keys):
                request = UnderstandRequest(
                    transcript_analysis_id=parent.transcript_analysis_id, **parent.consent
                )
                job = service.enqueue(asset, request, parent=parent, batch=batch)
                self.session.add(
                    ImportItem(
                        batch_id=batch.id,
                        key=item.key,
                        stage="UNDERSTANDING",
                        asset_id=asset.id,
                        transcript_id=parent.transcript_analysis_id,
                        understanding_id=job.id,
                        request={"recovery_of": str(parent.id)},
                        diagnostics={"recovery_of": str(parent.id)},
                    )
                )
        return batch

    def authorize_account(self, account_id):
        """Validate the named operator account without making a model request."""
        local_only(self.settings)
        if (
            not self.settings.media_understanding_enabled
            or self.settings.llm_provider != "openai_chatgpt"
            or self.settings.media_understanding_model not in VISION_MODELS
        ):
            raise DomainError(
                "VISION_PROVIDER_UNAVAILABLE", "Configure a supported local vision model", 503
            )
        ChatGPTService(self.settings).require_account(str(account_id))

    def pause(self, batch_id, paused):
        """Pause intake of new items while already leased work finishes."""
        self.get(batch_id, lock=True).paused = paused

    def retry(self, batch_id, key, *, acknowledge_inference=False):
        """Requeue one failed item and retain successful stages and prior usage."""
        self.get(batch_id, lock=True)
        row = self.session.scalar(
            select(ImportItem)
            .where(ImportItem.batch_id == batch_id, ImportItem.key == key)
            .with_for_update()
        )
        if row is None or row.status not in {"FAILED", "PARTIAL"}:
            raise DomainError("IMPORT_RETRY_UNAVAILABLE", "Choose a failed or partial item", 409)
        if row.request.get("recovery_of"):
            raise DomainError(
                "IMPORT_RETRY_UNAVAILABLE", "A recovery item has one joint attempt", 409
            )
        vision = (
            self.session.get(UnderstandingJob, row.understanding_id)
            if row.understanding_id
            else None
        )
        if vision and vision.usage and not acknowledge_inference:
            raise DomainError(
                "IMPORT_RETRY_CONSENT_REQUIRED",
                "Acknowledge that retry may spend remaining requests",
                409,
            )
        speech = self.session.get(MediaAnalysis, row.transcript_id) if row.transcript_id else None
        if speech and speech.status == "FAILED":
            row.transcript_id = None
        row.understanding_id = None
        row.status, row.stage = "PENDING", "INTAKE"
        row.error, row.finished_at = None, None
        row.diagnostics = {
            **row.diagnostics,
            "retry_count": row.diagnostics.get("retry_count", 0) + 1,
        }

    def summary(self, batch_id):
        """Report progress and account for each request by originating job, including retries."""
        batch = self.get(batch_id)
        items = self.session.scalars(
            select(ImportItem).where(ImportItem.batch_id == batch_id).order_by(ImportItem.key)
        ).all()
        counts = Counter(row.status for row in items)
        if counts["PENDING"] or counts["RUNNING"]:
            status = (
                "PAUSED"
                if batch.paused
                else ("RUNNING" if any(row.started_at for row in items) else "QUEUED")
            )
        else:
            status = (
                "FINISHED_WITH_ISSUES" if counts["FAILED"] or counts["PARTIAL"] else "SUCCEEDED"
            )
        jobs = self.session.scalars(
            select(UnderstandingJob)
            .where(UnderstandingJob.import_batch_id == batch_id)
            .order_by(UnderstandingJob.created_at, UnderstandingJob.id)
        )
        usage = [{"analysis_id": job.id, **request} for job in jobs for request in job.usage]
        receipts = [receipt for request in usage for receipt in request.get("transport", [])]
        return {
            "id": batch.id,
            "key": batch.key,
            "library_id": batch.library_id,
            "status": status,
            "paused": batch.paused,
            "counts": dict(counts),
            "concurrency": batch.concurrency,
            "operator": batch.operator,
            "model": batch.model,
            "request_budget": batch.request_budget,
            "requests_reserved": batch.requests_reserved,
            "requests_with_usage": sum(
                any(r.get("input_tokens") is not None for r in u.get("transport", []))
                for u in usage
            ),
            "requests_without_usage": sum(
                not any(r.get("input_tokens") is not None for r in u.get("transport", []))
                for u in usage
            ),
            "input_tokens": sum(r.get("input_tokens") or 0 for r in receipts),
            "output_tokens": sum(r.get("output_tokens") or 0 for r in receipts),
            "usage": usage,
            "items": [
                {
                    "key": row.key,
                    "status": row.status,
                    "stage": row.stage,
                    "asset_id": row.asset_id,
                    "transcript_id": row.transcript_id,
                    "understanding_id": row.understanding_id,
                    "error": row.error,
                    "diagnostics": row.diagnostics,
                    "started_at": row.started_at,
                    "finished_at": row.finished_at,
                }
                for row in items
            ],
        }


@dataclass(frozen=True)
class ItemClaim:
    item_id: UUID
    token: UUID


class BatchRunner:
    """Run at most the batch's configured number of items across all operator processes."""

    def __init__(self, factory, settings, *, storage=None, transcription=None, understanding=None):
        self.factory, self.settings = factory, settings
        self.storage = storage if storage is not None else media_storage(settings, factory)
        self.transcription = (
            transcription if transcription is not None else TranscriptionWorker(factory, settings)
        )
        self.understanding = (
            understanding if understanding is not None else UnderstandingWorker(factory, settings)
        )

    def claim(self, batch_id):
        """Claim one item or recover its checkpoints after an expired lease."""
        with self.factory.begin() as session:
            batch = Batches(session, self.settings).get(batch_id, lock=True)
            if batch.paused:
                return None
            moment = now()
            active = session.scalar(
                select(func.count())
                .select_from(ImportItem)
                .where(
                    ImportItem.batch_id == batch_id,
                    ImportItem.status == "RUNNING",
                    ImportItem.lease_until > moment,
                )
            )
            if active >= batch.concurrency:
                return None
            item = session.scalar(
                select(ImportItem)
                .where(
                    ImportItem.batch_id == batch_id,
                    or_(
                        ImportItem.status == "PENDING",
                        and_(
                            ImportItem.status == "RUNNING",
                            ImportItem.lease_until <= moment,
                        ),
                    ),
                )
                .order_by(
                    (ImportItem.status == "RUNNING").desc(),
                    ImportItem.started_at.asc().nulls_first(),
                    ImportItem.key,
                )
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if item is None:
                return None
            item.status, item.lease_token = "RUNNING", uuid4()
            item.started_at = item.started_at or moment
            self.extend(item)
            return ItemClaim(item.id, item.lease_token)

    def extend(self, row):
        """Keep a lease only for the time needed by the next stage."""
        settings = self.settings
        seconds = {
            "INTAKE": 4 * settings.media_process_timeout_seconds + 600,
            "TRANSCRIPTION": settings.transcription_timeout_seconds
            + 3 * settings.media_process_timeout_seconds
            + 120,
            "UNDERSTANDING": 2 * settings.media_understanding_timeout_seconds
            + 4 * settings.media_process_timeout_seconds
            + 300,
        }.get(row.stage, 60)
        row.lease_until = now() + timedelta(seconds=seconds)

    @staticmethod
    def owned(session, claim):
        row = session.scalar(
            select(ImportItem)
            .where(
                ImportItem.id == claim.item_id,
                ImportItem.status == "RUNNING",
                ImportItem.lease_token == claim.token,
                ImportItem.lease_until > now(),
            )
            .with_for_update()
        )
        if row is None:
            raise DomainError("IMPORT_LEASE_EXPIRED", "The import is being recovered", 409)
        return row

    def checkpoint(self, claim, stage=None):
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            if stage is not None:
                row.stage = stage
            self.extend(row)
            return row

    def finish(self, claim, status, error=None, **diagnostics):
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            row.status = status
            row.finished_at = now() if status in TERMINAL else None
            row.error = error
            row.diagnostics = {**row.diagnostics, **diagnostics}
            row.lease_token, row.lease_until = None, None

    def intake(self, claim, item):
        """Store the original independently of any downstream failure."""
        if item.asset_id is not None:
            return item.asset_id
        started = time.monotonic()
        source = ImportSource.model_validate(item.request)
        if source.sha256 is None and source.path.is_file():
            if not 0 < source.path.stat().st_size <= self.settings.media_max_bytes:
                raise DomainError(
                    "MEDIA_SIZE", "The file is empty or exceeds the upload limit", 413
                )
            source.sha256 = sha256(source.path)
            with self.factory.begin() as session:
                self.owned(session, claim).request = source.model_dump(mode="json")
        with self.factory() as session:
            batch = session.get(ImportBatch, item.batch_id)
            library = session.get(MediaLibrary, batch.library_id)
            asset = Intake(session, self.settings, self.storage).import_source(
                library, source, batch.operator
            )
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            row.asset_id = asset.id
            row.diagnostics = {
                **row.diagnostics,
                "intake_seconds": round(time.monotonic() - started, 3),
            }
        return asset.id

    def transcribe(self, claim, asset_id):
        """Queue and remember the exact Whisper job before running the worker."""
        with self.factory.begin() as session:
            item = self.owned(session, claim)
            batch = session.get(ImportBatch, item.batch_id)
            service = AnalysisService(session, self.settings)
            asset = service.library_asset(batch.library_id, asset_id)
            if not (
                asset.permissions.get("analyze_audio") and asset.permissions.get("store_dialogue")
            ):
                return None
            if item.transcript_id is None:
                request = AnalysisRequest(allow_audio_analysis=True, allow_dialogue_storage=True)
                item.transcript_id = service.enqueue_asset(asset, request, commit=False).id
            job_id = item.transcript_id
        self.transcription.process_once(job_id)
        with self.factory() as session:
            return session.get(MediaAnalysis, job_id)

    def understand(self, claim, asset_id, speech):
        """Reuse compatible results or queue an account-bound, budgeted Slice 2 job."""
        with self.factory.begin() as session:
            item = self.owned(session, claim)
            batch = session.get(ImportBatch, item.batch_id)
            service = UnderstandingService(session, self.settings)
            asset = service.transcripts.library_asset(batch.library_id, asset_id)
            if not asset.permissions.get("analyze_visual"):
                return None
            if item.understanding_id is None:
                frame_transfer = bool(
                    batch.request_budget and asset.permissions.get("transfer_frames")
                )
                transcript_id = speech.id if speech and speech.status == "SUCCEEDED" else None
                request = UnderstandRequest(
                    transcript_analysis_id=transcript_id,
                    allow_plan_inference=frame_transfer,
                    allow_frame_transfer=frame_transfer,
                    allow_dialogue_transfer=bool(
                        frame_transfer
                        and transcript_id
                        and asset.permissions.get("transfer_dialogue")
                    ),
                )
                item.understanding_id = service.enqueue(asset, request, batch=batch).id
            job_id = item.understanding_id
        return self.run_understanding(job_id)

    def run_understanding(self, job_id):
        asyncio.run(self.understanding.process_once(job_id))
        with self.factory() as session:
            return session.get(UnderstandingJob, job_id)

    def process_once(self, batch_id):
        """Advance one item. A recovered lease resumes the existing job IDs."""
        claim = self.claim(batch_id)
        if claim is None:
            return False
        try:
            item = self.checkpoint(claim)
            recovering = bool(item.request.get("recovery_of"))
            if recovering:
                with self.factory() as session:
                    speech = (
                        session.get(MediaAnalysis, item.transcript_id)
                        if item.transcript_id
                        else None
                    )
                vision = self.run_understanding(item.understanding_id)
            else:
                asset_id = self.intake(claim, item)
                self.checkpoint(claim, "TRANSCRIPTION")
                speech = self.transcribe(claim, asset_id)
                if speech and speech.status in ACTIVE:
                    self.finish(claim, "PENDING")
                    return True
                self.checkpoint(claim, "UNDERSTANDING")
                vision = self.understand(claim, asset_id, speech)
            if vision and vision.status in ACTIVE:
                self.finish(claim, "PENDING")
                return True
            if vision is None:
                self.finish(claim, "PARTIAL", {"code": "VISUAL_ANALYSIS_NOT_AUTHORIZED"})
            else:
                problem = vision.error or (speech.error if speech else None)
                status = "PARTIAL" if problem and vision.status == "SUCCEEDED" else vision.status
                self.finish(
                    claim,
                    status,
                    problem,
                    audio_state=vision.audio_state,
                    transcript=speech.diagnostics if speech else None,
                    transcript_error=speech.error if speech else None,
                    transcription_cache_hit=(recovering or speech.cache_hit) if speech else None,
                    understanding=vision.diagnostics,
                )
        except DomainError as exc:
            if exc.code == "IMPORT_LEASE_EXPIRED":
                return True
            status = (
                "PENDING"
                if exc.code in {"UNDERSTANDING_ACTIVE", "MEDIA_ANALYSIS_ACTIVE"}
                else "FAILED"
            )
            self.finish(claim, status, error_record(exc))
        except Exception as exc:
            logger.error(
                "media_import_failed item_id=%s type=%s", claim.item_id, type(exc).__name__
            )
            self.finish(
                claim,
                "FAILED",
                {"code": "IMPORT_INTERNAL", "message": "The item could not be processed"},
            )
        return True
