"""Ownership, physical media and the operator import queue."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MediaLibrary(Base):
    """A platform collection or the private library of one existing brand."""

    __tablename__ = "media_libraries"
    __table_args__ = (
        CheckConstraint(
            "(kind = 'PLATFORM' AND brand_id IS NULL) OR (kind = 'BRAND' AND brand_id IS NOT NULL)",
            name="media_library_owner",
        ),
        Index(
            "uq_platform_library", "kind", unique=True, postgresql_where=text("kind = 'PLATFORM'")
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(8))
    brand_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("brands.id", ondelete="CASCADE"), unique=True
    )


class MediaObject(Base):
    """A durable reservation or a published object at its exact storage location."""

    __tablename__ = "media_objects"
    __table_args__ = (
        CheckConstraint(
            "(backend = 'local' AND bucket IS NULL AND version_id IS NULL) "
            "OR (backend = 's3' AND bucket IS NOT NULL AND bucket_owner IS NOT NULL "
            "AND region IS NOT NULL)",
            name="media_object_location",
        ),
        Index("ix_media_object_expiry", "expires_at"),
    )
    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    backend: Mapped[str] = mapped_column(String(8))
    bucket: Mapped[str | None] = mapped_column(String(255))
    bucket_owner: Mapped[str | None] = mapped_column(String(12))
    region: Mapped[str | None] = mapped_column(String(40))
    version_id: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    # An expiry marks an unpublished reservation. Published objects have no expiry.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MediaFile(Base):
    """Canonical bytes and probe metadata, deduplicated inside one library."""

    __tablename__ = "media_files"
    library_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("media_libraries.id", ondelete="CASCADE"), primary_key=True
    )
    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    original_key: Mapped[str] = mapped_column(ForeignKey("media_objects.key"))
    normalized_key: Mapped[str | None] = mapped_column(ForeignKey("media_objects.key"))
    thumbnail_key: Mapped[str] = mapped_column(ForeignKey("media_objects.key"))
    details: Mapped[dict] = mapped_column(JSONB)


class ImportBatch(Base):
    """Freeze the operator, model and request allowance for a named import."""

    __tablename__ = "media_import_batches"
    __table_args__ = (
        UniqueConstraint("library_id", "key", name="uq_media_import_batch_key"),
        CheckConstraint(
            "0 <= requests_reserved AND requests_reserved <= request_budget "
            "AND (request_budget = 0 OR account_id IS NOT NULL)",
            name="media_import_budget",
        ),
        CheckConstraint("concurrency BETWEEN 1 AND 4", name="media_import_concurrency"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    library_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("media_libraries.id"))
    key: Mapped[str] = mapped_column(String(120))
    manifest_hash: Mapped[str] = mapped_column(String(64))
    operator: Mapped[str] = mapped_column(String(160))
    account_id: Mapped[UUID | None] = mapped_column(Uuid)
    model: Mapped[str] = mapped_column(String(100))
    concurrency: Mapped[int] = mapped_column(Integer)
    request_budget: Mapped[int] = mapped_column(Integer)
    requests_reserved: Mapped[int] = mapped_column(Integer, default=0)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ImportItem(Base):
    """Resume one explicitly supplied source from its last committed stage."""

    __tablename__ = "media_import_items"
    __table_args__ = (
        UniqueConstraint("batch_id", "key", name="uq_media_import_item_key"),
        CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','PARTIAL','FAILED')",
            name="media_import_item_status",
        ),
        Index("ix_media_import_claim", "batch_id", "status", "lease_until"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("media_import_batches.id", ondelete="CASCADE")
    )
    key: Mapped[str] = mapped_column(String(120))
    request: Mapped[dict] = mapped_column(JSONB)
    asset_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("media_assets.id"))
    transcript_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("media_analyses.id"))
    understanding_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("media_understandings.id")
    )
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    stage: Mapped[str] = mapped_column(String(24), default="INTAKE")
    error: Mapped[dict | None] = mapped_column(JSONB)
    diagnostics: Mapped[dict] = mapped_column(JSONB, default=dict)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
