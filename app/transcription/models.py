"""Durable analysis jobs, brand-scoped machine results and immutable correction revisions."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import now


class MachineTranscript(Base):
    """Reusable decoder result. User edits belong to their own analysis."""

    __tablename__ = "machine_transcripts"
    __table_args__ = (Index("uq_machine_transcript_key", "library_id", "cache_key", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("media_libraries.id", ondelete="CASCADE")
    )
    cache_key: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MediaAnalysis(Base):
    """One explicit, permission-bound analysis request against an original asset."""

    __tablename__ = "media_analyses"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')", name="media_analysis_status"
        ),
        Index("ix_media_analysis_claim", "status", "created_at"),
        Index(
            "uq_media_analysis_active",
            "asset_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING','RUNNING')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("media_assets.id", ondelete="CASCADE"), index=True
    )
    source_hash: Mapped[str] = mapped_column(String(64))
    requested_stream_index: Mapped[int | None] = mapped_column(Integer)
    config: Mapped[dict] = mapped_column(JSONB)
    permissions: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    machine_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("machine_transcripts.id", ondelete="CASCADE")
    )
    transcript_revision: Mapped[int | None] = mapped_column(Integer)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    diagnostics: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[dict | None] = mapped_column(JSONB)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TranscriptEdit(Base):
    """Cumulative per-segment corrections at a revision, separate from cached machine text."""

    __tablename__ = "transcript_edits"

    analysis_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("media_analyses.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    changes: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
