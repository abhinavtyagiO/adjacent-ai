"""Persist one approved new-video advertisement and its provider checkpoints."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Advertisement(Base):
    __tablename__ = "meta_advertisements"
    __table_args__ = (
        UniqueConstraint("workspace_id", "brand_id", "request_id"),
        Index("ix_meta_ads_next", "status", "next_at"),
        Index(
            "uq_meta_ads_configuration",
            "workspace_id",
            "brand_id",
            "configuration_hash",
            unique=True,
            postgresql_where=text("status <> 'REJECTED'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID]
    brand_id: Mapped[UUID] = mapped_column(ForeignKey("brands.id", ondelete="RESTRICT"))
    request_id: Mapped[UUID]
    configuration_hash: Mapped[str]
    configuration: Mapped[dict] = mapped_column(JSONB)
    release: Mapped[dict] = mapped_column(JSONB)
    remote: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str]
    pending: Mapped[str | None]
    error_code: Mapped[str | None]
    approval: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
