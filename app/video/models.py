"""Database records for private media, video instructions and completed renders."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.db import Base
from app.media_library.models import MediaLibrary
from app.models import now


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        Index(
            "uq_media_content",
            "library_id",
            "content_hash",
            "source_type",
            "purpose",
            "source_identity",
            unique=True,
        ),
        ForeignKeyConstraint(
            ["library_id", "content_hash"],
            ["media_files.library_id", "media_files.content_hash"],
            name="media_asset_file_fkey",
            ondelete="CASCADE",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    library_id: Mapped[uuid.UUID] = mapped_column(UUID, index=True)
    # Existing brand callers resolve ownership through the library.
    brand_id = column_property(
        select(MediaLibrary.brand_id)
        .where(MediaLibrary.id == library_id)
        .correlate_except(MediaLibrary)
        .scalar_subquery()
    )
    media_type: Mapped[str] = mapped_column(String(8))
    source_type: Mapped[str] = mapped_column(String(16))
    source_identity: Mapped[str] = mapped_column(String(120), default="")
    purpose: Mapped[str] = mapped_column(String(16))
    content_hash: Mapped[str] = mapped_column(String(64))
    original_key: Mapped[str] = mapped_column(String(512))
    normalized_key: Mapped[str | None] = mapped_column(String(512))
    thumbnail_key: Mapped[str] = mapped_column(String(512))
    details: Mapped[dict] = mapped_column(JSONB)
    permissions: Mapped[dict] = mapped_column(JSONB)
    provenance: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="READY")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class VideoSpec(Base):
    __tablename__ = "video_specs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["plan_id", "plan_revision"],
            ["creative_plan_revisions.plan_id", "creative_plan_revisions.revision"],
            name="video_spec_plan_fk",
            ondelete="CASCADE",
            match="FULL",
        ),
        CheckConstraint(
            "(schema_version = 1 AND plan_id IS NULL AND concept_id IS NOT NULL "
            "AND campaign_id IS NOT NULL) OR (schema_version = 2 AND plan_id IS NOT NULL "
            "AND concept_id IS NULL AND campaign_id IS NULL)",
            name="video_spec_version_owner",
        ),
        UniqueConstraint("plan_id", "plan_revision", name="uq_video_spec_plan_revision"),
    )
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    plan_id: Mapped[uuid.UUID | None] = mapped_column(UUID)
    plan_revision: Mapped[int | None] = mapped_column(Integer)
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    concept_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("creative_concepts.id", ondelete="CASCADE"), index=True
    )
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    revision: Mapped[int] = mapped_column(Integer, default=1)
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RenderJob(Base):
    __tablename__ = "render_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')", name="render_job_status"
        ),
        Index(
            "uq_active_render",
            "spec_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING','RUNNING')"),
        ),
        UniqueConstraint("spec_id", "request_key", name="uq_render_request"),
        Index("ix_render_claim", "status", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    spec_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("video_specs.id", ondelete="CASCADE"), index=True
    )
    request_key: Mapped[str | None] = mapped_column(String(100))
    spec_revision: Mapped[int] = mapped_column(Integer)
    inputs: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    diagnostics: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VideoArtifact(Base):
    __tablename__ = "video_artifacts"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("render_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    output_key: Mapped[str] = mapped_column(String(512))
    thumbnail_key: Mapped[str] = mapped_column(String(512))
    metadata_json: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ProductionJob(Base):
    """Freeze the approved creative and media authorization for an automatic video."""

    __tablename__ = "production_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')", name="production_job_status"
        ),
        Index("ix_production_concept", "concept_id", "created_at"),
        Index("ix_production_claim", "status", "created_at"),
        Index(
            "uq_active_production",
            "concept_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING','RUNNING')"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    concept_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("creative_concepts.id", ondelete="CASCADE")
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("production_jobs.id", ondelete="SET NULL")
    )
    video_spec_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("video_specs.id", ondelete="SET NULL")
    )
    render_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("render_jobs.id", ondelete="SET NULL"), unique=True
    )
    concept_revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    stage: Mapped[str] = mapped_column(String(24), default="QUEUED")
    mode: Mapped[str] = mapped_column(String(16))
    inputs: Mapped[dict] = mapped_column(JSONB)
    diagnostics: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[dict | None] = mapped_column(JSONB)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MediaSearchCache(Base):
    """Shared Pixabay results and request limits survive worker restarts."""

    __tablename__ = "media_search_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
