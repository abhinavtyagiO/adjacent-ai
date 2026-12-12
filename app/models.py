"""Relational ownership, offerings, sources and jobs; flexible profile sections use JSONB."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now() -> datetime:
    return datetime.now(UTC)


class Brand(Base):
    __tablename__ = "brands"
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    website_url: Mapped[str] = mapped_column(String(2048), unique=True)
    name: Mapped[str | None] = mapped_column(String(300))
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Profile(Base):
    __tablename__ = "profiles"
    __table_args__ = (CheckConstraint("status IN ('DRAFT', 'CONFIRMED')", name="profile_status"),)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("brands.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(20), default="DRAFT")
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    sections: Mapped[dict] = mapped_column(JSONB)
    provenance: Mapped[list] = mapped_column(JSONB, default=list)
    warnings: Mapped[list] = mapped_column(JSONB, default=list)
    provider: Mapped[str | None] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(200))
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("extraction_jobs.id", ondelete="SET NULL")
    )
    pipeline_metadata: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )


class Offering(Base):
    __tablename__ = "offerings"
    __table_args__ = (Index("uq_offering_position", "brand_id", "position", unique=True),)
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("brands.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(300))
    details: Mapped[dict] = mapped_column(JSONB)


class ExtractionJob(Base):
    __tablename__ = "extraction_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','FAILED','INSUFFICIENT_DATA')",
            name="job_status",
        ),
        CheckConstraint("kind IN ('EXTRACTION','MARKETING')", name="job_kind"),
        Index("ix_jobs_claim", "status", "available_at"),
        Index(
            "uq_active_job",
            "brand_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING','RUNNING')"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("brands.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="PENDING")
    kind: Mapped[str] = mapped_column(String(20), default="EXTRACTION", server_default="EXTRACTION")
    source_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("extraction_jobs.id", ondelete="SET NULL")
    )
    replace_reviewed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    diagnostics: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    base_revision: Mapped[int] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[dict | None] = mapped_column(JSONB)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    selected_offering_key: Mapped[str | None] = mapped_column(String(300))
    chatgpt_account_id: Mapped[uuid.UUID | None] = mapped_column(UUID)
    factual_model: Mapped[str | None] = mapped_column(String(200))
    marketing_model: Mapped[str | None] = mapped_column(String(200))
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))


class SourceDocument(Base):
    __tablename__ = "source_documents"
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("brands.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("extraction_jobs.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[str] = mapped_column(String(50), default="website")
    url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_metadata: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )


class CatalogProduct(Base):
    """Observed lightweight catalog, independent from the editable deep BIP offering."""

    __tablename__ = "catalog_products"
    __table_args__ = (Index("uq_catalog_product", "brand_id", "product_key", unique=True),)
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("brands.id", ondelete="CASCADE"), index=True
    )
    product_key: Mapped[str] = mapped_column(String(2048))
    source_job_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("extraction_jobs.id", ondelete="CASCADE")
    )
    offering_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("offerings.id", ondelete="SET NULL")
    )
    details: Mapped[dict] = mapped_column(JSONB)


class CustomerConcern(Base):
    """Website problem/need signal, never a measured audience or buyer persona."""

    __tablename__ = "customer_concerns"
    __table_args__ = (Index("uq_customer_concern", "brand_id", "concern_key", unique=True),)
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("brands.id", ondelete="CASCADE"), index=True
    )
    concern_key: Mapped[str] = mapped_column(String(300))
    source_job_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("extraction_jobs.id", ondelete="CASCADE")
    )
    details: Mapped[dict] = mapped_column(JSONB)


# Register Phase 2 tables with the shared Alembic metadata.
from app.creative import models as creative_models  # noqa: E402,F401
from app.creative.engine import models as creative_engine_models  # noqa: E402,F401
from app.media_library import models as media_library_models  # noqa: E402,F401
from app.media_understanding import models as media_understanding_models  # noqa: E402,F401
from app.social import models as social_models  # noqa: E402,F401
from app.transcription import models as transcription_models  # noqa: E402,F401
from app.video import models as video_models  # noqa: E402,F401
