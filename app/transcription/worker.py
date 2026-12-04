"""PostgreSQL-backed worker that analyzes one verified original at a time."""

import hashlib
import json
import logging
import signal
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.db import session_factory
from app.errors import DomainError
from app.media_library.storage import media_storage
from app.models import now
from app.transcription.audio import choose_audio, extract_audio
from app.transcription.engine import LocalWhisper
from app.transcription.models import MachineTranscript, MediaAnalysis
from app.transcription.schemas import TranscriptData, TranscriptionConfig
from app.transcription.service import PRIVATE_GRANTS, check_asset
from app.video.models import MediaAsset
from app.video.process import MediaProcessor
from app.video.service import stage_original

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Claim:
    """A lease token prevents expired workers from publishing their results."""

    id: UUID
    token: UUID


class TranscriptionWorker:
    """Stage originals, reuse machine results and persist a terminal state under the lease."""

    def __init__(self, factory, settings, decoder=None, storage=None):
        self.factory = factory
        self.settings = settings
        self.decoder = decoder if decoder is not None else LocalWhisper(settings)
        self.storage = media_storage(settings, factory, local=storage)
        self.processor = MediaProcessor(settings.media_process_timeout_seconds)

    def claim(self, job_id=None) -> Claim | None:
        """Fail interrupted jobs and take the next pending job without blocking another worker."""
        with self.factory.begin() as session:
            expired = session.scalars(
                select(MediaAnalysis)
                .where(
                    MediaAnalysis.status == "RUNNING",
                    MediaAnalysis.lease_until <= now(),
                )
                .with_for_update(skip_locked=True)
            )
            for row in expired:
                self.fail(
                    row,
                    DomainError(
                        "TRANSCRIPTION_LEASE_EXPIRED",
                        "Transcription stopped. Queue it again to retry.",
                    ),
                )
            scope = (
                MediaAnalysis.id == job_id
                if job_id is not None
                else MediaAnalysis.asset_id.in_(
                    select(MediaAsset.id).where(MediaAsset.brand_id.is_not(None))
                )
            )
            row = session.scalar(
                select(MediaAnalysis)
                .where(MediaAnalysis.status == "PENDING", scope)
                .order_by(MediaAnalysis.created_at, MediaAnalysis.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            token = uuid4()
            row.status, row.started_at, row.lease_token = "RUNNING", now(), token
            row.lease_until = row.started_at + timedelta(
                seconds=self.settings.transcription_timeout_seconds
                + 3 * self.settings.media_process_timeout_seconds
                + 30
            )
            row.diagnostics = {"stage": "staging"}
            return Claim(row.id, token)

    @staticmethod
    def owned(session, claim, *, lock=True):
        """Read a running job only while this worker's lease is still valid."""
        query = select(MediaAnalysis).where(
            MediaAnalysis.id == claim.id,
            MediaAnalysis.status == "RUNNING",
            MediaAnalysis.lease_token == claim.token,
            MediaAnalysis.lease_until > now(),
        )
        return session.scalar(query.with_for_update() if lock else query)

    @staticmethod
    def current_asset(session, row):
        """Recheck original identity and private permissions before processing and publishing."""
        asset = session.get(MediaAsset, row.asset_id)
        if not asset or asset.content_hash != row.source_hash:
            raise DomainError("ORIGINAL_MEDIA_CHANGED", "The original video has changed", 409)
        check_asset(asset)
        if row.permissions != PRIVATE_GRANTS or (
            asset.brand_id is None
            and not (
                asset.permissions.get("analyze_audio") and asset.permissions.get("store_dialogue")
            )
        ):
            raise DomainError(
                "TRANSCRIPTION_PERMISSION_REQUIRED",
                "Private audio or dialogue permission is missing",
                422,
            )
        return asset

    def checkpoint(self, claim, stage):
        """Record a stage and stop work when the job is no longer ours."""
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            if not row:
                raise DomainError("TRANSCRIPTION_LEASE_EXPIRED", "Transcription lease expired", 409)
            row.diagnostics = {**row.diagnostics, "stage": stage}
        logger.info("transcription_stage job_id=%s stage=%s", claim.id, stage)

    @staticmethod
    def cache_key(source_hash, audio, config, model_identity):
        """Key a result by bytes, resolved track, actual model files and decoding settings."""
        data = {
            "source_hash": source_hash,
            "audio": audio.model_dump(mode="json") if audio else None,
            "config": config.model_dump(mode="json"),
            "model_identity": model_identity,
        }
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def analyze(self, claim, asset, config, stream_index, folder, metrics):
        """Inspect the original clock and only decode audio on a cache miss."""
        original = folder / "original"
        stage_original(self.storage, asset, original)
        self.checkpoint(claim, "probing")
        source = choose_audio(
            self.processor.probe(original), asset.details["duration_seconds"], stream_index
        )
        track = source.track if source else None
        identity = self.decoder.identity(config) if track else None
        key = self.cache_key(asset.content_hash, track, config, identity)
        if identity:
            metrics["model_files_sha256"] = identity
        with self.factory() as session:
            cached = session.scalar(
                select(MachineTranscript.id).where(
                    MachineTranscript.library_id == asset.library_id,
                    MachineTranscript.cache_key == key,
                )
            )
        if cached:
            return key, None
        if not source:
            return key, TranscriptData(outcome="NO_AUDIO", audio=None)
        self.checkpoint(claim, "extracting_audio")
        audio = folder / "speech.wav"
        started = time.monotonic()
        extracted = extract_audio(self.processor, original, source, audio)
        metrics["audio_extraction_seconds"] = round(time.monotonic() - started, 3)
        if not extracted:
            return key, TranscriptData(outcome="NO_RELIABLE_SPEECH", audio=track)
        self.checkpoint(claim, "transcribing")
        result, measure = self.decoder.decode(audio, config, track)
        metrics.update(measure)
        return key, result

    def complete(self, claim, key, result, metrics):
        """Link a single immutable result even if another worker filled the cache first."""
        with self.factory.begin() as session:
            row = self.owned(session, claim)
            if not row:
                return
            asset = self.current_asset(session, row)
            inserted = None
            if result is not None:
                inserted = session.scalar(
                    insert(MachineTranscript)
                    .values(
                        library_id=asset.library_id,
                        cache_key=key,
                        payload=result.model_dump(mode="json"),
                    )
                    .on_conflict_do_nothing(index_elements=["library_id", "cache_key"])
                    .returning(MachineTranscript.id)
                )
            cached = session.scalar(
                select(MachineTranscript).where(
                    MachineTranscript.library_id == asset.library_id,
                    MachineTranscript.cache_key == key,
                )
            )
            if cached is None:
                raise DomainError(
                    "TRANSCRIPT_CACHE_UNAVAILABLE", "The cached result is unavailable", 409
                )
            row.machine_id, row.transcript_revision = cached.id, 1
            row.cache_hit = inserted is None
            row.status, row.finished_at = "SUCCEEDED", now()
            row.lease_token = row.lease_until = None
            row.diagnostics = {
                **metrics,
                "stage": "finished",
                "outcome": cached.payload["outcome"],
                "audio": cached.payload["audio"],
                "segment_count": len(cached.payload["segments"]),
            }
        logger.info("transcription_completed job_id=%s cache_hit=%s", claim.id, inserted is None)

    @staticmethod
    def fail(row, error):
        """Persist sanitized failure information without mutating the original asset."""
        row.status, row.finished_at = "FAILED", now()
        row.lease_token = row.lease_until = None
        row.error = {"code": error.code, "message": error.message}
        row.diagnostics = {
            **row.diagnostics,
            "failed_stage": row.diagnostics.get("stage"),
            "stage": "finished",
        }

    def process_once(self, job_id=None):
        """Process one job and return whether a queue item was found."""
        claim = self.claim(job_id)
        if not claim:
            return False
        started = time.monotonic()
        metrics = {}
        try:
            with self.factory() as session:
                row = self.owned(session, claim, lock=False)
                if not row:
                    return True
                asset = self.current_asset(session, row)
                config = TranscriptionConfig.model_validate(row.config)
                stream_index = row.requested_stream_index
            with tempfile.TemporaryDirectory(prefix="adjacent-transcript-") as directory:
                key, result = self.analyze(
                    claim, asset, config, stream_index, Path(directory), metrics
                )
            metrics["processing_seconds"] = round(time.monotonic() - started, 3)
            self.complete(claim, key, result, metrics)
        except Exception as exc:
            error = (
                exc
                if isinstance(exc, DomainError)
                else DomainError(
                    "TRANSCRIPTION_INTERNAL", "Analysis failed. The original video is still saved."
                )
            )
            logger.warning(
                "transcription_failed job_id=%s code=%s type=%s",
                claim.id,
                error.code,
                type(exc).__name__,
            )
            with self.factory.begin() as session:
                row = self.owned(session, claim)
                if row:
                    self.fail(row, error)
                    row.diagnostics = {
                        **row.diagnostics,
                        **metrics,
                        "processing_seconds": round(time.monotonic() - started, 3),
                    }
        return True


def main():
    """Poll the existing PostgreSQL instance until interrupted."""
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    factory = session_factory(settings.database_url)
    worker = TranscriptionWorker(factory, settings)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        while not stop.is_set():
            try:
                if worker.process_once():
                    continue
            except Exception as exc:
                logger.error("transcription_poll_failed type=%s", type(exc).__name__)
            stop.wait(settings.worker_poll_seconds)
    finally:
        factory.kw["bind"].dispose()


if __name__ == "__main__":
    main()
