"""Run bounded visual and joint analysis over verified originals and saved transcripts."""

import asyncio
import hashlib
import logging
import signal
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.db import session_factory
from app.errors import DomainError
from app.media_library.models import ImportBatch
from app.media_library.storage import media_storage
from app.media_understanding.evidence import (
    audio_context,
    overlaps,
    validate_moments,
    validate_visual,
)
from app.media_understanding.frames import extract_frames
from app.media_understanding.inference import PlanVision
from app.media_understanding.models import UnderstandingJob, VisualEvidence
from app.media_understanding.schemas import EVIDENCE_VERSION, Moment, MomentCandidates, VisualResult
from app.media_understanding.service import UnderstandingService, duration_ms, frame_key, moment_row
from app.models import now
from app.transcription.service import check_asset
from app.video.models import MediaAsset
from app.video.process import MediaProcessor
from app.video.service import stage_original

logger = logging.getLogger(__name__)


def affected_windows(cards, before, after):
    """Refresh cards whose source dialogue changed within their time range or lead-in."""
    original = {row["id"]: row for row in before}
    revised = {row["id"]: row for row in after}
    changes = [
        (revised.get(key) or original[key])
        for key in original.keys() | revised.keys()
        if original.get(key) != revised.get(key)
    ]
    windows = [
        {k: card.payload[k] for k in ("key", "start_ms", "end_ms")}
        for card in cards
        if any(overlaps(card.payload["start_ms"], card.payload["end_ms"], s) for s in changes)
    ]
    outside = sum(
        not any(overlaps(w["start_ms"], w["end_ms"], s) for w in windows) for s in changes
    )
    return windows, outside


def budget_dialogue(speech, windows=None):
    """Send only relevant speech, with a fixed text allowance and explicit omission count."""
    rows = [
        item
        for item in speech
        if windows is None
        or any(overlaps(window["start_ms"], window["end_ms"], item) for window in windows)
    ]
    retained = []
    remaining = 12000
    for item in rows:
        cost = len(item["text"]) + 140
        if cost <= remaining:
            retained.append(item)
            remaining -= cost
    return retained, len(rows) - len(retained)


class UnderstandingWorker:
    """Use the existing PostgreSQL lease pattern and reserve each model call before sending."""

    def __init__(self, factory, settings, analyzer=PlanVision, storage=None):
        self.factory, self.settings, self.analyzer = factory, settings, analyzer
        self.storage = media_storage(settings, factory, local=storage)
        self.processor = MediaProcessor(settings.media_process_timeout_seconds)

    def claim(self, job_id=None):
        """Expire interrupted work and claim one pending job."""
        with self.factory.begin() as session:
            expired = session.scalars(
                select(UnderstandingJob)
                .where(
                    UnderstandingJob.status == "RUNNING",
                    UnderstandingJob.lease_until <= now(),
                )
                .with_for_update(skip_locked=True)
            )
            for row in expired:
                row.status = "PARTIAL" if row.visual_id else "FAILED"
                row.error = {
                    "code": "UNDERSTANDING_LEASE_EXPIRED",
                    "message": "Media analysis stopped",
                }
                row.finished_at, row.lease_token, row.lease_until = now(), None, None
            scope = (
                UnderstandingJob.id == job_id
                if job_id is not None
                else UnderstandingJob.import_batch_id.is_(None)
            )
            row = session.scalar(
                select(UnderstandingJob)
                .where(UnderstandingJob.status == "PENDING", scope)
                .order_by(UnderstandingJob.created_at, UnderstandingJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            row.diagnostics = {"stage": "frames"}
            row.status, row.started_at, row.lease_token = "RUNNING", now(), uuid4()
            row.lease_until = row.started_at + timedelta(
                seconds=2 * self.settings.media_understanding_timeout_seconds
                + 4 * self.settings.media_process_timeout_seconds
                + 90
            )
            return row.id, row.lease_token

    @staticmethod
    def owned(session, claim, *, lock=True):
        """Fence every state change with a live lease."""
        job_id, token = claim
        query = select(UnderstandingJob).where(
            UnderstandingJob.id == job_id,
            UnderstandingJob.lease_token == token,
            UnderstandingJob.status == "RUNNING",
            UnderstandingJob.lease_until > now(),
        )
        row = session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise DomainError("UNDERSTANDING_LEASE_EXPIRED", "The analysis lease expired", 409)
        return row

    def visual(self, claim, job, asset):
        """Cache frames by library, source, model and sampling rules."""
        if job.parent_id and job.import_batch_id:
            with self.factory() as session:
                service = UnderstandingService(session, self.settings)
                parent = service.job(asset, job.parent_id)
                recovered = service.recovery_visual(asset, parent)
                if (
                    job.visual_id != recovered.id
                    or job.transcript_revision != parent.transcript_revision
                ):
                    raise DomainError(
                        "MOMENT_RECOVERY_INPUT_CHANGED", "The pinned recovery evidence changed", 409
                    )
                return recovered, True
        key = hashlib.sha256(
            f"{EVIDENCE_VERSION}:{job.model}:{asset.content_hash}".encode()
        ).hexdigest()
        query = select(VisualEvidence).where(
            VisualEvidence.library_id == asset.library_id,
            VisualEvidence.cache_key == key,
        )
        with self.factory() as session:
            cached = session.scalar(query)
        if cached:
            with self.factory.begin() as session:
                self.owned(session, claim).visual_id = cached.id
            return cached, True
        if job.parent_id:
            raise DomainError(
                "VISUAL_CACHE_REQUIRED", "Refresh requires the previously saved visual evidence"
            )
        visual_id = uuid4()
        prefix = f"libraries/{asset.library_id}/visual/{visual_id}"
        with tempfile.TemporaryDirectory(prefix="adjacent-original-frames-") as directory:
            folder = Path(directory)
            original = folder / "original"
            stage_original(self.storage, asset, original)
            results = extract_frames(self.processor, original, folder, duration_ms(asset))
            objects = [
                self.storage.stage(f"{prefix}/{result.frame.id}.jpg", result.path)
                for result in results
            ]
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            created = session.scalar(
                insert(VisualEvidence)
                .values(
                    id=visual_id,
                    library_id=asset.library_id,
                    frame_prefix=prefix,
                    cache_key=key,
                    source_hash=asset.content_hash,
                    frames=[result.frame.model_dump() for result in results],
                )
                .on_conflict_do_nothing(index_elements=["library_id", "cache_key"])
                .returning(VisualEvidence.id)
            )
            visual = session.scalar(query)
            if created is not None:
                self.storage.publish(session, objects)
            row.visual_id = visual.id
            return visual, created is None

    def images(self, visual, frames):
        """Verify stored image bytes before sending them to the allowed provider."""
        pictures = []
        for frame in frames:
            with self.storage.read(frame_key(visual, frame["id"])) as handle:
                data = handle.read(128 * 1024 + 1)
            if len(data) > 128 * 1024 or hashlib.sha256(data).hexdigest() != frame["sha256"]:
                raise DomainError(
                    "VISUAL_EVIDENCE_CHANGED", "A saved evidence frame failed verification"
                )
            pictures.append((f"{frame['id']} at {frame['at_ms']} ms", data))
        return pictures

    async def infer(self, claim, provider, stage, payload, images):
        """Persist a call reservation even if the process dies before usage is returned."""
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            if len(row.usage) >= (1 if row.parent_id else 2) or (
                row.parent_id and stage != "moments"
            ):
                raise DomainError(
                    "VISION_CALL_BUDGET", "The media analysis request limit is exhausted"
                )
            if row.import_batch_id is not None:
                self.reserve_batch_request(session, row)
            row.diagnostics = {**row.diagnostics, "stage": stage}
            index = len(row.usage)
            row.usage = [
                *row.usage,
                {"stage": stage, "status": "reserved", "image_count": len(images)},
            ]
        started = time.monotonic()
        before = len(provider.usage_records)
        result_status = "failed"
        try:
            result = await getattr(provider, stage)(payload, images)
            result_status = "succeeded"
            return result
        finally:
            records = provider.usage_records[before:]
            with self.factory.begin() as session:
                row = self.owned(session, claim)
                row.usage = [
                    *row.usage[:index],
                    {
                        **row.usage[index],
                        "status": result_status,
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                        "transport": records,
                    },
                ]

    @staticmethod
    def reserve_batch_request(session, job):
        """Charge each request to exactly the operator and batch saved on the job."""
        reserved = session.scalar(
            update(ImportBatch)
            .where(
                ImportBatch.id == job.import_batch_id,
                ImportBatch.account_id.is_not(None),
                ImportBatch.account_id == job.account_id,
                ImportBatch.model == job.model,
                ImportBatch.requests_reserved < ImportBatch.request_budget,
            )
            .values(requests_reserved=ImportBatch.requests_reserved + 1)
            .returning(ImportBatch.id)
        )
        if reserved is None:
            raise DomainError(
                "IMPORT_INFERENCE_BUDGET", "No authorized requests remain in this batch", 409
            )

    def original_context(self, claim):
        """Read the current asset and pinned transcript in one short transaction."""
        with self.factory() as session:
            job = self.owned(session, claim, lock=False)
            asset = session.get(MediaAsset, job.asset_id)
            if not asset or asset.content_hash != job.source_hash:
                raise DomainError("ORIGINAL_MEDIA_CHANGED", "The original video has changed", 409)
            check_asset(asset)
            service = UnderstandingService(session, self.settings)
            if asset.brand_id is None:
                if job.import_batch_id is None:
                    raise DomainError(
                        "IMPORT_BATCH_REQUIRED", "Queue platform media through its batch", 403
                    )
                service.check_platform_consent(asset, job.consent)
            state, speech = audio_context(asset, service.transcript(asset, job), job.consent)
            cards, windows, outside = [], None, 0
            if job.parent_id and not job.import_batch_id:
                parent = service.job(asset, job.parent_id)
                cards = service.cards(parent)
                _, old_speech = audio_context(
                    asset, service.transcript(asset, parent), parent.consent
                )
                windows, outside = affected_windows(cards, old_speech, speech)
            return job, asset, state, speech, cards, windows, outside

    async def process_once(self, job_id=None):
        """Save visual progress before joint interpretation and never retry a model call."""
        claim = self.claim(job_id)
        if claim is None:
            return False
        started = time.monotonic()
        diagnostics = {"evidence_version": EVIDENCE_VERSION}
        stage = "frames"
        try:
            job, asset, state, speech, prior, windows, outside = self.original_context(claim)
            if job.parent_id and job.import_batch_id:
                diagnostics["recovery_of"] = str(job.parent_id)
            visual, cache_hit = self.visual(claim, job, asset)
            diagnostics.update(
                frame_cache_hit=cache_hit,
                frame_count=len(visual.frames),
                frame_seconds=round(time.monotonic() - started, 3),
                visual_cache_hit=bool(visual.observations),
                changes_outside_moments=outside,
            )
            with self.factory.begin() as session:
                self.owned(session, claim).audio_state = state

            if not job.consent["allow_plan_inference"] or not job.consent["allow_frame_transfer"]:
                raise DomainError(
                    "VISION_INFERENCE_NOT_AUTHORIZED", "Authorize plan usage and frame transfer"
                )
            stage = "vision"
            provider = None
            if not visual.observations:
                if job.parent_id:
                    raise DomainError(
                        "VISUAL_CACHE_REQUIRED", "Refresh requires saved visual observations"
                    )
                provider = self.analyzer(self.settings, job)
                raw = await self.infer(
                    claim,
                    provider,
                    "observations",
                    {"frames": visual.frames, "duration_ms": duration_ms(asset)},
                    self.images(visual, visual.frames),
                )
                result = VisualResult.model_validate(raw)
                validate_visual(result.observations, visual.frames)
                with self.factory.begin() as session:
                    self.owned(session, claim)
                    persisted = session.get(VisualEvidence, visual.id, with_for_update=True)
                    if not persisted.observations:
                        persisted.observations = [o.model_dump() for o in result.observations]
                    visual = persisted

            stage = "joint"
            result = MomentCandidates(moments=[], reason=None)
            frames, bounded = [], []
            if windows != []:
                provider = provider or self.analyzer(self.settings, job)
                frames = [
                    f
                    for f in visual.frames
                    if windows is None
                    or any(w["start_ms"] <= f["at_ms"] < w["end_ms"] for w in windows)
                ]
                frame_ids = {frame["id"] for frame in frames}
                observations = [
                    obs for obs in visual.observations if set(obs["frame_ids"]) & frame_ids
                ]
                bounded, omitted = budget_dialogue(speech, windows)
                diagnostics["omitted_dialogue_segments"] = omitted
                payload = {
                    "duration_ms": duration_ms(asset),
                    "frames": frames,
                    "observations": observations,
                    "audio_state": state,
                    "speech": bounded,
                    "refresh_windows": windows,
                }
                raw = await self.infer(
                    claim, provider, "moments", payload, self.images(visual, frames)
                )
                result = MomentCandidates.model_validate(raw)
            accepted, diagnostics["moment_validation"] = validate_moments(
                result, frames, bounded, state, duration_ms(asset), windows
            )
            requested_keys = {window["key"] for window in windows or []}
            unchanged = [card for card in prior if card.key not in requested_keys]
            self.finish(claim, result.reason, accepted, unchanged, state, diagnostics, started)
        except Exception as exc:
            error = (
                exc
                if isinstance(exc, DomainError)
                else DomainError(
                    "UNDERSTANDING_FAILED", "Media understanding could not be completed"
                )
            )
            logger.warning(
                "media_understanding_stopped job_id=%s stage=%s code=%s type=%s",
                claim[0],
                stage,
                error.code,
                type(exc).__name__,
            )
            self.fail(claim, error, stage, diagnostics, started)
        return True

    def finish(self, claim, reason, accepted, unchanged, state, diagnostics, started):
        """Publish searchable cards together. Reuse unaffected snapshots on refresh."""
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            for card in unchanged:
                session.add(
                    moment_row(
                        row.id,
                        1,
                        Moment.model_validate(card.payload),
                        card.dialogue_evidence,
                        card.origin,
                    )
                )
            for moment, evidence in accepted:
                session.add(moment_row(row.id, 1, moment, evidence))
            count = len(accepted) + len(unchanged)
            validation = diagnostics["moment_validation"]
            row.moment_revision = 1 if count else None
            partial = (
                not count
                or state not in {"NO_AUDIO", "DIALOGUE"}
                or diagnostics.get("omitted_dialogue_segments", 0)
                or validation["rejected"]
                or validation["normalized_audio"]
                or validation["unrefreshed_keys"]
            )
            row.status = "PARTIAL" if partial else "SUCCEEDED"
            if not count and validation["rejected"]:
                row.error = {key: validation["rejected"][0][key] for key in ("code", "message")}
                diagnostics["failed_stage"] = "joint"
            row.diagnostics = {
                **diagnostics,
                "stage": "finished",
                "visual_ready": True,
                "moment_count": count,
                "moment_result_reason": reason.replace("\x00", "") if reason else reason,
                "refreshed_moments": len(accepted)
                if row.parent_id and not row.import_batch_id
                else 0,
                "reused_moments": len(unchanged),
                "processing_seconds": round(time.monotonic() - started, 3),
            }
            row.finished_at, row.lease_token, row.lease_until = now(), None, None

    def fail(self, claim, error, stage, diagnostics, started):
        """Keep completed evidence after unavailable vision, refused output or deadline errors."""
        with self.factory.begin() as session:
            try:
                row = self.owned(session, claim)
            except DomainError:
                return
            visual = session.get(VisualEvidence, row.visual_id) if row.visual_id else None
            row.status = "PARTIAL" if visual else "FAILED"
            row.error = {"code": error.code, "message": error.message}
            row.diagnostics = {
                **diagnostics,
                "stage": "finished",
                "failed_stage": stage,
                "visual_ready": bool(visual and visual.observations),
                "processing_seconds": round(time.monotonic() - started, 3),
            }
            row.finished_at, row.lease_token, row.lease_until = now(), None, None


async def serve():
    """Poll the same PostgreSQL and media storage as the transcription worker."""
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    factory = session_factory(settings.database_url)
    worker = UnderstandingWorker(factory, settings)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    try:
        while not stop.is_set():
            try:
                if await worker.process_once():
                    continue
            except Exception as exc:
                logger.error("media_understanding_poll_failed type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
            except TimeoutError:
                pass
    finally:
        factory.kw["bind"].dispose()


if __name__ == "__main__":
    asyncio.run(serve())
