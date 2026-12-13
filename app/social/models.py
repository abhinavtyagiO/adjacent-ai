"""Store a short-lived login attempt separately from each confirmed brand connection."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class LoginAttempt(Base):
    __tablename__ = "social_login_attempts"
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    brand_id: Mapped[UUID] = mapped_column(
        ForeignKey("brands.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[UUID] = mapped_column(unique=True, default=uuid4)
    session_hash: Mapped[str]
    config_hash: Mapped[str]
    state_hash: Mapped[str | None] = mapped_column(unique=True)
    ticket_hash: Mapped[str | None]
    reconnect_id: Mapped[UUID | None]
    payload: Mapped[bytes | None]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class SocialConnection(Base):
    __tablename__ = "social_connections"
    __table_args__ = (UniqueConstraint("workspace_id", "brand_id", "provider", "account_id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID]
    brand_id: Mapped[UUID] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"))
    provider: Mapped[str]
    account_id: Mapped[str]
    credential: Mapped[bytes]
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str]
    snapshot: Mapped[dict] = mapped_column(JSONB)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(default=1)
    __mapper_args__ = {"version_id_col": version}


class ReelPublication(Base):
    """An operator-approved dispatch of one exact render to one Instagram account."""

    __tablename__ = "reel_publications"
    __table_args__ = (
        UniqueConstraint("workspace_id", "brand_id", "request_id"),
        Index("ix_reel_dispatch", "status", "next_at"),
        Index("ix_reel_brand", "workspace_id", "brand_id", "created_at"),
        Index(
            "uq_reel_active_target",
            "workspace_id",
            "brand_id",
            "render_id",
            "account_id",
            unique=True,
            postgresql_where=text("status NOT IN ('CANCELLED','FAILED','MISSED')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID]
    brand_id: Mapped[UUID] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"))
    request_id: Mapped[UUID]
    render_id: Mapped[UUID]
    connection_id: Mapped[UUID]
    account_id: Mapped[str]
    username: Mapped[str]
    caption: Mapped[str]
    schedule_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    timezone: Mapped[str]
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str]
    release: Mapped[dict] = mapped_column(JSONB)
    authorization: Mapped[dict] = mapped_column(JSONB)
    container_id: Mapped[str | None]
    media_id: Mapped[str | None]
    permalink: Mapped[str | None]
    error_code: Mapped[str | None]
    polls: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    preparation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_ms: Mapped[int | None]
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(default=1)
    __mapper_args__ = {"version_id_col": version}
