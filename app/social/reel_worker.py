"""Run the durable Instagram queue with the existing PostgreSQL deployment."""

import logging
from datetime import timedelta
from time import sleep

import httpx
from sqlalchemy import select

from app.config import get_settings
from app.db import get_factory
from app.errors import DomainError
from app.models import now
from app.social.meta import Meta
from app.social.models import ReelPublication
from app.social.reels import LATE_WINDOW, PUBLISH_SCOPE, connection
from app.social.releases import resolve_release, stage_reel
from app.social.routes import context
from app.social.security import Access, unseal

logger = logging.getLogger(__name__)
POLL = timedelta(minutes=1)
RECONCILIATION_DELAY = timedelta(seconds=90)
QUEUE = {"QUEUED", "PROCESSING", "DISPATCHING", "VERIFYING", "PUBLISHED"}


class ReelWorker:
    def __init__(self, factory, provider, stage=stage_reel):
        self.factory = factory
        self.provider = provider
        self.stage = stage

    def account(self, db, job, *, validate):
        settings = get_settings()
        if (
            job.workspace_id != settings.social_workspace_id
            or job.brand_id not in settings.social_brand_ids
        ):
            raise DomainError(
                "BRAND_UNAVAILABLE", "Instagram access is disabled for this brand.", 404
            )
        owner = Access(job.workspace_id, job.brand_id, job.authorization["session"])
        row = connection(db, owner, job.connection_id)
        if row.account_id != job.account_id:
            raise DomainError("REEL_ACCOUNT_CHANGED", "The approved account changed.", 409)
        grant = unseal(context(row), row.credential)
        if validate:
            scopes = self.provider.scopes(grant)
            if PUBLISH_SCOPE not in (scopes or []):
                raise DomainError(
                    "REEL_SCOPE_REQUIRED", "Reconnect Instagram with publishing access.", 403
                )
            if not any(a["id"] == job.account_id for a in self.provider.accounts(grant)):
                raise DomainError(
                    "REEL_ACCOUNT_UNAVAILABLE", "The account is no longer shared.", 403
                )
        return grant["token"]

    @staticmethod
    def stop(job, status, reason=None):
        job.status, job.next_at, job.error_code = status, None, reason

    def run_once(self):
        settings = get_settings()
        if not settings.instagram_publishing_enabled or not settings.social_workspace_id:
            return False
        dispatch_id = None
        with self.factory.begin() as db:
            job = db.scalar(
                select(ReelPublication)
                .where(
                    ReelPublication.status.in_(QUEUE),
                    ReelPublication.next_at <= now(),
                    ReelPublication.schedule_at <= now(),
                    ReelPublication.workspace_id == settings.social_workspace_id,
                )
                .order_by(ReelPublication.next_at, ReelPublication.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if job is None:
                return False
            try:
                if job.status == "PUBLISHED":
                    self.permalink(db, job)
                elif job.status in {"DISPATCHING", "VERIFYING"}:
                    self.reconcile(db, job)
                else:
                    if self.prepare(db, job, settings):
                        dispatch_id = job.id
            except DomainError as exc:
                if job.status in {"VERIFYING", "DISPATCHING"}:
                    self.defer_reconciliation(job)
                elif job.status == "PUBLISHED":
                    self.retry_permalink(job)
                elif (
                    exc.status >= 500
                    and job.polls < 4
                    and now() + POLL <= job.schedule_at + LATE_WINDOW
                ):
                    job.polls += 1
                    job.next_at = now() + POLL
                    job.error_code = exc.code
                else:
                    self.stop(job, "FAILED", exc.code)
        if dispatch_id:
            self.dispatch(dispatch_id)
        return True

    def prepare(self, db, job, settings):
        if now() > job.schedule_at + LATE_WINDOW:
            self.stop(job, "MISSED", "REEL_WINDOW_EXPIRED")
            return False
        token = self.account(db, job, validate=job.status == "QUEUED")
        if job.status == "QUEUED":
            if not self.provider.publishing_quota(job.account_id, token):
                self.stop(job, "FAILED", "REEL_QUOTA_EXHAUSTED")
                return False
            release, _ = resolve_release(db, job.brand_id, job.render_id)
            if release != job.release:
                self.stop(job, "FAILED", "REEL_INPUT_CHANGED")
                return False
            url = self.stage(release, job.id, settings)
            job.container_id = self.provider.create_reel(
                job.account_id,
                token,
                url,
                job.caption,
                job.authorization["request"]["ai_generated"],
            )
            job.status, job.next_at, job.polls = "PROCESSING", now() + POLL, 0
            job.error_code = None
            return False
        status = self.provider.container_status(job.container_id, token)
        if status == "FINISHED":
            # This checkpoint commits *before* sending the only publish request.
            job.status = "DISPATCHING"
            job.dispatched_at = now()
            job.next_at = now() + RECONCILIATION_DELAY
            job.polls = 0
            return True
        if status == "PUBLISHED":
            self.stop(job, "PUBLISHED", "REEL_MEDIA_ID_UNAVAILABLE")
        elif status in {"ERROR", "EXPIRED"}:
            self.stop(job, "FAILED", f"REEL_CONTAINER_{status}")
        elif job.polls >= 4:
            self.stop(job, "FAILED", "REEL_PROCESSING_TIMEOUT")
        else:
            job.polls += 1
            job.next_at = now() + POLL
        return False

    def dispatch(self, job_id):
        with self.factory.begin() as db:
            job = db.get(ReelPublication, job_id, with_for_update=True)
            if job is None or job.status != "DISPATCHING" or job.next_at <= now():
                return
            try:
                require_window = job.schedule_at <= now() <= job.schedule_at + LATE_WINDOW
                if not require_window:
                    self.stop(job, "MISSED", "REEL_WINDOW_EXPIRED")
                    return
                token = self.account(db, job, validate=True)
                if resolve_release(db, job.brand_id, job.render_id)[0] != job.release:
                    self.stop(job, "FAILED", "REEL_INPUT_CHANGED")
                    return
                if not self.provider.publishing_quota(job.account_id, token):
                    self.stop(job, "FAILED", "REEL_QUOTA_EXHAUSTED")
                    return
            except DomainError as exc:
                self.stop(job, "FAILED", exc.code)
                return
            if now() > job.schedule_at + LATE_WINDOW:
                self.stop(job, "MISSED", "REEL_WINDOW_EXPIRED")
                return
            try:
                job.media_id = self.provider.publish_reel(job.account_id, token, job.container_id)
            except DomainError:
                # A timeout or malformed response says nothing about whether the Reel exists.
                job.status, job.next_at = "VERIFYING", now() + POLL
                return
            job.status, job.next_at, job.error_code = "PUBLISHED", now(), None
            job.polls = 0

    def reconcile(self, db, job):
        token = self.account(db, job, validate=False)
        status = self.provider.container_status(job.container_id, token)
        if status == "PUBLISHED":
            self.stop(job, "PUBLISHED", "REEL_MEDIA_ID_UNAVAILABLE")
        elif status == "EXPIRED":
            self.stop(job, "FAILED", f"REEL_CONTAINER_{status}")
        else:
            self.defer_reconciliation(job)

    def defer_reconciliation(self, job):
        if job.polls >= 4:
            self.stop(job, "REVIEW_REQUIRED", "REEL_PUBLISH_UNCERTAIN")
        else:
            job.status, job.next_at = "VERIFYING", now() + POLL
            job.polls += 1

    def permalink(self, db, job):
        token = self.account(db, job, validate=False)
        job.permalink = self.provider.reel_permalink(job.media_id, token) or None
        if job.permalink:
            self.stop(job, "PUBLISHED")
        else:
            self.retry_permalink(job)

    def retry_permalink(self, job):
        if job.polls >= 4:
            self.stop(job, "PUBLISHED", "REEL_PERMALINK_UNAVAILABLE")
        else:
            job.polls += 1
            job.next_at = now() + POLL


def main():
    settings = get_settings()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not settings.instagram_publishing_enabled:
        logger.info("Reel publication worker is disabled by configuration")
        return
    with httpx.Client(timeout=httpx.Timeout(12, connect=5), trust_env=False) as client:
        worker = ReelWorker(get_factory(settings.database_url), Meta(settings, client))
        while True:
            try:
                if worker.run_once():
                    continue
            except Exception as exc:
                logger.error("reel_poll_failed type=%s", type(exc).__name__)
            sleep(settings.worker_poll_seconds)


if __name__ == "__main__":
    main()
