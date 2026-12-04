"""PostgreSQL records for cached evidence, leased jobs and searchable card versions."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import now


class VisualEvidence(Base):
    """Frame manifest and independently reusable visual-only observations."""

    __tablename__ = "media_visual_evidence"
    __table_args__ = (Index("uq_visual_evidence_cache", "library_id", "cache_key", unique=True),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    library_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("media_libraries.id", ondelete="CASCADE")
    )
    frame_prefix: Mapped[str] = mapped_column(String(400))
    cache_key: Mapped[str] = mapped_column(String(64))
    source_hash: Mapped[str] = mapped_column(String(64))
    frames: Mapped[list] = mapped_column(JSONB)
    observations: Mapped[list] = mapped_column(JSONB, default=list)


class UnderstandingJob(Base):
    """One bounded inference authorization, pinned to a source and transcript revision."""

    __tablename__ = "media_understandings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','PARTIAL','FAILED')",
            name="media_understanding_status",
        ),
        Index("ix_understanding_claim", "status", "created_at"),
        Index(
            "uq_understanding_active",
            "asset_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING','RUNNING')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    asset_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("media_assets.id", ondelete="CASCADE"), index=True
    )
    source_hash: Mapped[str] = mapped_column(String(64))
    parent_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("media_understandings.id", ondelete="SET NULL")
    )
    transcript_analysis_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("media_analyses.id", ondelete="CASCADE")
    )
    transcript_revision: Mapped[int | None] = mapped_column(Integer)
    visual_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("media_visual_evidence.id", ondelete="SET NULL")
    )
    import_batch_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("media_import_batches.id"), index=True
    )
    account_id: Mapped[UUID | None] = mapped_column(Uuid)
    model: Mapped[str] = mapped_column(String(100))
    consent: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    audio_state: Mapped[str] = mapped_column(String(24), default="TRANSCRIPT_MISSING")
    moment_revision: Mapped[int | None] = mapped_column(Integer)
    diagnostics: Mapped[dict] = mapped_column(JSONB, default=dict)
    usage: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[dict | None] = mapped_column(JSONB)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MomentVersion(Base):
    """Immutable snapshot of a card and the text used for brand-scoped search."""

    __tablename__ = "media_moment_versions"
    __table_args__ = (Index("ix_media_moment_search", "search_vector", postgresql_using="gin"),)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("media_understandings.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(8), primary_key=True)
    origin: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict] = mapped_column(JSONB)
    dialogue_evidence: Mapped[list] = mapped_column(JSONB)
    search_text: Mapped[str] = mapped_column(Text)
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple'::regconfig, search_text)", persisted=True)
    )
