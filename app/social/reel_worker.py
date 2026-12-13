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
PREPARATION_LEASE = timedelta(minutes=4)
QUEUE = {"QUEUED", "PROCESSING", "DISPATCHING", "VERIFYING", "PUBLISHED"}


class ReelWorker:
    def __init__(self, factory, provider, stage=stage_reel):
        self.factory = factory
        self.provider = provider
        self.stage = stage

    def account(self, db, job, *, validate, lock=False):
        settings = get_settings()
        if (
            job.workspace_id != settings.social_workspace_id
            or job.brand_id not in settings.social_brand_ids
        ):
            raise DomainError(
                "BRAND_UNAVAILABLE", "Instagram access is disabled for this brand.", 404
            )
        owner = Access(job.workspace_id, job.brand_id, job.authorization["session"])
        row = connection(db, owner, job.connection_id, lock=lock)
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
        work = None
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
            if job.status in {"QUEUED", "PROCESSING"}:
                if now() > job.schedule_at + LATE_WINDOW:
                    self.stop(job, "MISSED", "REEL_WINDOW_EXPIRED")
                    return True
                if job.preparation_started_at is None:
                    job.preparation_started_at = now()
                job.status, job.next_at = "PROCESSING", now() + PREPARATION_LEASE
                db.flush()
                work = job.id, job.version
            else:
                try:
                    if job.status == "PUBLISHED":
                        self.permalink(db, job)
                    else:
                        self.reconcile(db, job)
                except DomainError:
                    if job.status == "PUBLISHED":
                        self.retry_permalink(job)
                    else:
                        self.defer_reconciliation(job)
        if work:
            self.process(*work, settings)
        return True

    def process(self, job_id, version, settings):
        """Do remote preparation without a write lock, then discard stale results."""
        container = None
        state = None
        token = None
        failure = None
        with self.factory() as db:
            job = db.get(ReelPublication, job_id)
            if not self.current(job, version):
                return
            try:
                token = self.account(db, job, validate=not job.container_id)
                if not job.container_id:
                    self.verify_release(db, job, token)
                    url = self.stage(job.release, job.id, settings)
                    container = self.provider.create_reel(
                        job.account_id,
                        token,
                        url,
                        job.caption,
                        job.authorization["request"]["ai_generated"],
                    )
                else:
                    state = self.provider.container_status(job.container_id, token)
                    if state == "FINISHED":
                        token = self.account(db, job, validate=True)
                        self.verify_release(db, job, token)
            except DomainError as exc:
                failure = exc

        dispatch = None
        with self.factory.begin() as db:
            job = db.get(ReelPublication, job_id, with_for_update=True)
            if not self.current(job, version):
                return
            if failure:
                if (
                    failure.status >= 500
                    and job.polls < 4
                    and now() + POLL <= job.schedule_at + LATE_WINDOW
                ):
                    job.polls += 1
                    job.next_at, job.error_code = now() + POLL, failure.code
                else:
                    self.stop(job, "FAILED", failure.code)
            elif container:
                job.container_id, job.next_at = container, now() + POLL
                job.polls, job.error_code = 0, None
            elif state == "FINISHED":
                if now() > job.schedule_at + LATE_WINDOW:
                    self.stop(job, "MISSED", "REEL_WINDOW_EXPIRED")
                    return
                try:
                    # Check current grants again after the network preflight and under row locks.
                    self.check_dispatch(db, job, token)
                except DomainError as exc:
                    self.stop(job, "FAILED", exc.code)
                    return
                job.status, job.next_at = "DISPATCHING", now() + RECONCILIATION_DELAY
                job.dispatched_at = now()
                job.processing_ms = int(
                    (job.dispatched_at - job.preparation_started_at).total_seconds() * 1000
                )
                job.polls = 0
                db.flush()
                dispatch = job.version, job.account_id, job.container_id
            elif state == "PUBLISHED":
                self.stop(job, "PUBLISHED", "REEL_MEDIA_ID_UNAVAILABLE")
            elif state in {"ERROR", "EXPIRED"}:
                self.stop(job, "FAILED", f"REEL_CONTAINER_{state}")
            elif job.polls >= 4:
                self.stop(job, "FAILED", "REEL_PROCESSING_TIMEOUT")
            else:
                job.polls += 1
                job.next_at = now() + POLL
        if dispatch:
            self.dispatch(job_id, token, *dispatch)

    @staticmethod
    def current(job, version):
        return job is not None and job.status == "PROCESSING" and job.version == version

    def verify_release(self, db, job, token):
        if resolve_release(db, job.brand_id, job.render_id)[0] != job.release:
            raise DomainError("REEL_INPUT_CHANGED", "Review the rendered video.", 409)
        if not self.provider.publishing_quota(job.account_id, token):
            raise DomainError("REEL_QUOTA_EXHAUSTED", "Instagram publishing quota reached.", 429)

    def check_dispatch(self, db, job, token):
        if resolve_release(db, job.brand_id, job.render_id, lock=True)[0] != job.release:
            raise DomainError("REEL_INPUT_CHANGED", "Review the rendered video.", 409)
        if self.account(db, job, validate=False, lock=True) != token:
            raise DomainError("REEL_CONNECTION_CHANGED", "Reconnect or reschedule.", 409)

    def dispatch(self, job_id, token, version, account, container):
        # Only the owner that committed this checkpoint may issue the external POST.
        with self.factory.begin() as db:
            job = db.get(ReelPublication, job_id, with_for_update=True)
            if (
                job is None
                or job.status != "DISPATCHING"
                or job.version != version
                or job.next_at <= now()
            ):
                return
            if now() > job.schedule_at + LATE_WINDOW:
                job.dispatched_at = None
                self.stop(job, "MISSED", "REEL_WINDOW_EXPIRED")
                return
            try:
                self.check_dispatch(db, job, token)
            except DomainError as exc:
                job.dispatched_at = None
                self.stop(job, "FAILED", exc.code)
                return
            try:
                job.media_id = self.provider.publish_reel(account, token, container)
            except DomainError:
                job.status, job.next_at = "VERIFYING", now() + POLL
                job.error_code = "REEL_PUBLISH_UNCERTAIN"
                return
            job.status, job.next_at, job.error_code = "PUBLISHED", now(), None
            job.polls = 0

    def reconcile(self, db, job):
        token = self.account(db, job, validate=False)
        status = self.provider.container_status(job.container_id, token)
        if status == "PUBLISHED":
            self.stop(job, "PUBLISHED", "REEL_MEDIA_ID_UNAVAILABLE")
        elif status in {"EXPIRED", "ERROR"}:
            self.stop(job, "REVIEW_REQUIRED", "REEL_PUBLISH_UNCERTAIN")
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
        permalink, timestamp = self.provider.reel_details(job.media_id, token)
        job.permalink = permalink or job.permalink
        job.published_at = timestamp or job.published_at
        if job.permalink and job.published_at:
            self.stop(job, "PUBLISHED")
        else:
            self.retry_permalink(job)

    def retry_permalink(self, job):
        if job.polls >= 4:
            self.stop(
                job,
                "PUBLISHED",
                "REEL_TIMESTAMP_UNAVAILABLE" if job.permalink else "REEL_PERMALINK_UNAVAILABLE",
            )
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
