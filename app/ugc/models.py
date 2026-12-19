"""Operator-owned records. Media bytes and acquisition grants stay in the existing catalogue."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import now


class Record:
    key: Mapped[str] = mapped_column(primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB)
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class Creator(Record, Base):
    __tablename__ = "ugc_creators"
    version: Mapped[int]
    state: Mapped[str]


class Hook(Record, Base):
    __tablename__ = "ugc_hooks"


class Generation(Record, Base):
    __tablename__ = "ugc_generation"
    status: Mapped[str] = mapped_column(index=True)
    fingerprint: Mapped[str]


class Observation(Record, Base):
    __tablename__ = "ugc_observations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["plan_id", "revision"],
            ["creative_plan_revisions.plan_id", "creative_plan_revisions.revision"],
            ondelete="CASCADE",
        ),
    )
    plan_id: Mapped[UUID]
    revision: Mapped[int]


class ResearchPattern(Record, Base):
    __tablename__ = "ugc_research_patterns"


class HookReference(Record, Base):
    __tablename__ = "ugc_hook_references"
    pattern: Mapped[str] = mapped_column(ForeignKey("ugc_research_patterns.key"), index=True)
    latest: Mapped[date]


class HookMetric(Base):
    __tablename__ = "ugc_hook_metrics"
    reference: Mapped[str] = mapped_column(ForeignKey("ugc_hook_references.key"), primary_key=True)
    observed: Mapped[date] = mapped_column(primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB)
