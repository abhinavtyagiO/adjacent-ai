"""Authenticated scheduling and publication read models."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.routes import DB, authorize
from app.config import get_settings
from app.errors import DomainError
from app.models import now
from app.social.models import ReelPublication, SocialConnection
from app.social.releases import delivery_ready, resolve_release
from app.social.routes import Owner, private_response

LATE_WINDOW = timedelta(minutes=15)
PUBLISH_SCOPE = "instagram_content_publish"
router = APIRouter(
    prefix="/v1/brands/{brand_id}/social/reels",
    tags=["workspace-workflow"],
    dependencies=[Depends(authorize), Depends(private_response)],
)


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scheduled_at: AwareDatetime | None = None
    timezone: str = Field("UTC", max_length=80)

    def execution_time(self):
        try:
            zone = ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise DomainError("INVALID_TIMEZONE", "Choose a valid timezone.", 422) from None
        if self.scheduled_at is None:
            return now()
        if self.scheduled_at.utcoffset() != self.scheduled_at.astimezone(zone).utcoffset():
            raise DomainError(
                "INVALID_TIMEZONE", "The time offset does not match the timezone.", 422
            )
        target = self.scheduled_at.astimezone(UTC)
        if target <= now():
            raise DomainError("INVALID_SCHEDULE", "Choose a future publication time.", 422)
        return target


class ReelRequest(Schedule):
    render_id: UUID
    connection_id: UUID
    request_id: UUID
    caption: str = Field("", max_length=2200)
    approved: Literal[True]
    ai_generated: bool = False


class ReelView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    render_id: UUID
    connection_id: UUID
    username: str
    caption: str
    schedule_at: datetime
    timezone: str
    status: str
    media_id: str | None
    permalink: str | None
    error_code: str | None
    dispatched_at: datetime | None
    published_at: datetime | None
    processing_ms: int | None


class Eligibility(BaseModel):
    ready: bool
    caption: str = ""
    reason: str | None = None


def require_enabled():
    if not get_settings().instagram_publishing_enabled:
        raise DomainError("REEL_DISABLED", "Reel publishing is disabled in this workspace.", 503)


def publications(owner):
    return select(ReelPublication).where(
        ReelPublication.workspace_id == owner.workspace, ReelPublication.brand_id == owner.brand
    )


def locked(db, owner, publication_id):
    row = db.scalar(
        publications(owner).where(ReelPublication.id == publication_id).with_for_update()
    )
    if row is None:
        raise DomainError("REEL_UNAVAILABLE", "Publication was not found.", 404)
    return row


@router.get("/eligibility/{render_id}")
def eligibility(render_id: UUID, owner: Owner, db: DB) -> Eligibility:
    try:
        require_enabled()
        if not delivery_ready(get_settings()):
            raise DomainError(
                "REEL_STORAGE_REQUIRED", "Configure the private S3 delivery bucket.", 503
            )
        _, caption = resolve_release(db, owner.brand, render_id)
    except DomainError as exc:
        return Eligibility(ready=False, reason=exc.message)
    return Eligibility(ready=True, caption=caption[:2200])


@router.get("")
def list_reels(owner: Owner, db: DB, render_id: UUID | None = None) -> list[ReelView]:
    rows = publications(owner)
    if render_id:
        rows = rows.where(ReelPublication.render_id == render_id)
    else:
        rows = rows.where(
            ReelPublication.status.in_(
                (
                    "QUEUED",
                    "PROCESSING",
                    "DISPATCHING",
                    "VERIFYING",
                    "MISSED",
                    "FAILED",
                    "REVIEW_REQUIRED",
                )
            )
        )
    return [
        ReelView.model_validate(row)
        for row in db.scalars(
            rows.order_by(ReelPublication.schedule_at, ReelPublication.created_at.desc()).limit(100)
        )
    ]


def connection(db, owner, connection_id, *, lock=False):
    row = db.get(SocialConnection, connection_id, with_for_update={"read": True} if lock else None)
    if row is None or (row.workspace_id, row.brand_id, row.provider) != (
        owner.workspace,
        owner.brand,
        "instagram",
    ):
        raise DomainError(
            "REEL_ACCOUNT_UNAVAILABLE", "Choose a connected Instagram account for this brand.", 404
        )
    if row.status != "CONNECTED" or (row.expires_at and row.expires_at <= now()):
        raise DomainError("RECONNECT_REQUIRED", "Reconnect the Instagram account.", 403)
    if PUBLISH_SCOPE not in (row.snapshot.get("scopes") or []):
        raise DomainError(
            "REEL_SCOPE_REQUIRED", "Reconnect Instagram with content publishing access.", 403
        )
    return row


def commit(db):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise DomainError(
            "REEL_DUPLICATE", "This video already has a publication for that account.", 409
        ) from None


@router.post("", status_code=202)
def enqueue_reel(body: ReelRequest, owner: Owner, db: DB) -> ReelView:
    require_enabled()
    saved = db.scalar(publications(owner).where(ReelPublication.request_id == body.request_id))
    request = body.model_dump(mode="json")
    if saved:
        if saved.authorization["request"] != request:
            raise DomainError(
                "REEL_REQUEST_CHANGED", "A different publication used this request ID.", 409
            )
        return ReelView.model_validate(saved)
    if not delivery_ready(get_settings()):
        raise DomainError("REEL_STORAGE_REQUIRED", "Configure the private S3 delivery bucket.", 503)
    target = body.execution_time()
    account = connection(db, owner, body.connection_id)
    release, _ = resolve_release(db, owner.brand, body.render_id)
    earlier_dispatch = db.scalar(
        publications(owner)
        .where(
            ReelPublication.render_id == body.render_id,
            ReelPublication.account_id == account.account_id,
            ReelPublication.dispatched_at.is_not(None),
        )
        .limit(1)
    )
    if earlier_dispatch:
        raise DomainError(
            "REEL_DUPLICATE", "This render already has a dispatch record for that account.", 409
        )
    row = ReelPublication(
        workspace_id=owner.workspace,
        brand_id=owner.brand,
        request_id=body.request_id,
        render_id=body.render_id,
        connection_id=account.id,
        account_id=account.account_id,
        username=account.snapshot["username"],
        caption=body.caption,
        schedule_at=target,
        timezone=body.timezone,
        next_at=target,
        status="QUEUED",
        release=release,
        created_at=now(),
        authorization={
            "request": request,
            "approved_at": now().isoformat(),
            "session": owner.session,
            "schedule_changes": [],
        },
    )
    db.add(row)
    commit(db)
    return ReelView.model_validate(row)


@router.post("/{publication_id}/reschedule")
def reschedule(publication_id: UUID, body: Schedule, owner: Owner, db: DB) -> ReelView:
    require_enabled()
    row = locked(db, owner, publication_id)
    if body.scheduled_at is None:
        raise DomainError("INVALID_SCHEDULE", "Choose a new publication time.", 422)
    if row.dispatched_at or row.status not in {"QUEUED", "PROCESSING", "MISSED", "FAILED"}:
        raise DomainError("REEL_ALREADY_DISPATCHED", "This publication cannot be rescheduled.", 409)
    account = connection(db, owner, row.connection_id)
    if (
        account.account_id != row.account_id
        or resolve_release(db, owner.brand, row.render_id)[0] != row.release
    ):
        raise DomainError("REEL_INPUT_CHANGED", "Review the exact video and account again.", 409)
    target = body.execution_time()
    event = {
        "from": row.schedule_at.isoformat(),
        "to": target.isoformat(),
        "at": now().isoformat(),
        "session": owner.session,
    }
    row.authorization = {
        **row.authorization,
        "schedule_changes": [*row.authorization["schedule_changes"], event],
    }
    row.schedule_at = row.next_at = target
    row.timezone, row.status, row.error_code, row.polls = body.timezone, "QUEUED", None, 0
    row.container_id = row.preparation_started_at = row.processing_ms = None
    commit(db)
    return ReelView.model_validate(row)


@router.post("/{publication_id}/cancel")
def cancel(publication_id: UUID, owner: Owner, db: DB) -> ReelView:
    row = locked(db, owner, publication_id)
    if row.dispatched_at or row.status not in {"QUEUED", "PROCESSING", "CANCELLED"}:
        raise DomainError(
            "REEL_ALREADY_DISPATCHED", "Cancellation is available before dispatch.", 409
        )
    if row.status in {"QUEUED", "PROCESSING"}:
        row.status, row.next_at = "CANCELLED", None
        row.authorization = {
            **row.authorization,
            "cancelled_at": now().isoformat(),
            "cancelled_by": owner.session,
        }
        commit(db)
    return ReelView.model_validate(row)
