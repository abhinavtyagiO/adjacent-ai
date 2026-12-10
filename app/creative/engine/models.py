"""Durable media-aware creative runs, call receipts and immutable plan content."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import now


class CreativeRun(Base):
    """One pinned request from a brand confirmation or a campaign brief."""

    __tablename__ = "creative_runs"
    __table_args__ = (
        UniqueConstraint("brand_id", "request_key", name="uq_creative_run_request"),
        ForeignKeyConstraint(
            ["campaign_id", "brand_id"],
            ["campaigns.id", "campaigns.brand_id"],
            name="creative_run_campaign_brand_fk",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "(entry_point = 'ONBOARDING' AND campaign_id IS NULL AND brief_revision IS NULL) "
            "OR (entry_point = 'CAMPAIGN' AND campaign_id IS NOT NULL "
            "AND brief_revision IS NOT NULL)",
            name="creative_run_entry",
        ),
        CheckConstraint("status IN ('PENDING','RUNNING','FINISHED')", name="creative_run_status"),
        Index("ix_creative_run_queue", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    brand_id: Mapped[UUID] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"), index=True)
    campaign_id: Mapped[UUID | None]
    parent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("creative_runs.id", ondelete="SET NULL")
    )
    entry_point: Mapped[str]
    brand_revision: Mapped[int]
    brief_revision: Mapped[int | None]
    request_key: Mapped[str]
    request_hash: Mapped[str]
    status: Mapped[str] = mapped_column(default="PENDING")
    stage: Mapped[str] = mapped_column(default="QUEUED")
    outcome: Mapped[str | None]
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inputs: Mapped[dict] = mapped_column(JSONB)
    research: Mapped[dict] = mapped_column(JSONB)
    catalogue: Mapped[dict | None] = mapped_column(JSONB)
    diagnostics: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CreativeRunCall(Base):
    """Reserve a single dispatch per stage and retain its parsed result and usage."""

    __tablename__ = "creative_run_calls"
    run_id: Mapped[UUID] = mapped_column(
        ForeignKey("creative_runs.id", ondelete="CASCADE"), primary_key=True
    )
    stage: Mapped[str] = mapped_column(primary_key=True)
    state: Mapped[str]
    input_digest: Mapped[str]
    reserved_tokens: Mapped[int]
    result: Mapped[dict | None] = mapped_column(JSONB)
    usage: Mapped[list] = mapped_column(JSONB, default=list)
    error_code: Mapped[str | None]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CreativePlanRevision(Base):
    """A candidate's exact copy, timing and review decision for a single revision."""

    __tablename__ = "creative_plan_revisions"
    __table_args__ = (
        UniqueConstraint("run_id", "candidate_key", "revision", name="uq_creative_plan_candidate"),
        CheckConstraint("revision > 0", name="creative_plan_revision_positive"),
    )
    plan_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    revision: Mapped[int] = mapped_column(primary_key=True, default=1)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("creative_runs.id", ondelete="CASCADE"))
    candidate_key: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    decision: Mapped[dict] = mapped_column(JSONB)
    approval: Mapped[dict | None] = mapped_column(JSONB)
    private_render_decision: Mapped[dict | None] = mapped_column(JSONB)
    feedback: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CreativePlanMedia(Base):
    """Pin the acquisition and optional moment revision independently of model aliases."""

    __tablename__ = "creative_plan_media"
    __table_args__ = (
        ForeignKeyConstraint(
            ["plan_id", "revision"],
            ["creative_plan_revisions.plan_id", "creative_plan_revisions.revision"],
            name="creative_plan_media_plan_fk",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["analysis_id", "moment_revision", "moment_key"],
            [
                "media_moment_versions.analysis_id",
                "media_moment_versions.revision",
                "media_moment_versions.key",
            ],
            name="creative_plan_media_moment_fk",
            match="FULL",
        ),
    )
    plan_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    slot: Mapped[str] = mapped_column(primary_key=True)
    asset_id: Mapped[UUID] = mapped_column(ForeignKey("media_assets.id"), index=True)
    analysis_id: Mapped[UUID | None]
    moment_revision: Mapped[int | None]
    moment_key: Mapped[str | None]
    source_hash: Mapped[str]
    selection: Mapped[dict] = mapped_column(JSONB)
