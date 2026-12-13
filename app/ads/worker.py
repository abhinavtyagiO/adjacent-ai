"""Prepare one Meta video ad, checkpointing each provider write before dispatch."""

import hashlib
import logging
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

import httpx
from sqlalchemy import select

from app.ads.configuration import AdConfiguration
from app.ads.delivery import APPROVAL_TTL, approval_hash, verify_delivery
from app.ads.meta import Marketing, unavailable
from app.ads.models import Advertisement
from app.ads.routes import grant_for
from app.config import get_settings
from app.db import get_factory
from app.errors import DomainError
from app.media_library.storage import media_storage
from app.models import now
from app.social.releases import resolve_release
from app.social.security import Access

logger = logging.getLogger(__name__)
WAIT = timedelta(seconds=30)
LEASE = timedelta(minutes=10)
STAGES = ("video", "image", "campaign", "adset", "creative", "ad")
PAUSED_STAGES = {"campaign", "adset", "ad"}


def stage_file(release, path, settings):
    digest = hashlib.sha256()
    size = 0
    with path.open("wb") as output:
        for block in media_storage(settings).stream(release["output_key"]):
            size += len(block)
            if size > release["file_bytes"]:
                break
            digest.update(block)
            output.write(block)
    if size != release["file_bytes"] or digest.hexdigest() != release["sha256"]:
        raise DomainError("AD_VIDEO_CHANGED", "The approved video bytes changed.", 409)


def prepare_stage(meta, grant, ad, remote, step, release, settings, name):
    account = ad.ad_account_id
    if step in {"video", "image"}:
        with TemporaryDirectory() as directory:
            video = Path(directory) / "video.mp4"
            stage_file(release, video, settings)
            if step == "video":
                with video.open("rb") as source:
                    return meta.create(
                        f"{account}/advideos",
                        grant,
                        {"title": name},
                        files={"source": ("video.mp4", source, "video/mp4")},
                    )
            image = Path(directory) / "cover.jpg"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=540:-2",
                    str(image),
                ],
                check=True,
                timeout=30,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with image.open("rb") as source:
                result = meta.post(
                    f"{account}/adimages",
                    grant,
                    {},
                    files={"filename": ("cover.jpg", source, "image/jpeg")},
                )
            images = result.get("images")
            item = images.get("cover.jpg") if isinstance(images, dict) else None
            value = item.get("hash") if isinstance(item, dict) else None
            if (
                not isinstance(value, str)
                or not value.isascii()
                or not value.isalnum()
                or len(value) > 128
            ):
                raise unavailable()
            return value
    if step == "campaign":
        return meta.create(f"{account}/campaigns", grant, ad.campaign_fields(name))
    if step == "adset":
        return meta.create(f"{account}/adsets", grant, ad.adset_fields(name, remote["campaign"]))
    if step == "creative":
        return meta.create(
            f"{account}/adcreatives",
            grant,
            ad.creative_fields(name, remote["video"], remote["image"]),
        )
    return meta.create(
        f"{account}/ads",
        grant,
        {
            "name": name,
            "adset_id": remote["adset"],
            "creative": {"creative_id": remote["creative"]},
            "status": "PAUSED",
        },
    )


class AdWorker:
    def __init__(self, factory, meta, settings):
        self.factory, self.meta, self.settings = factory, meta, settings

    def run_once(self):
        if not self.settings.meta_ads_enabled:
            return False
        with self.factory.begin() as db:
            row = db.scalar(
                select(Advertisement)
                .where(
                    Advertisement.workspace_id == self.settings.social_workspace_id,
                    Advertisement.brand_id.in_(self.settings.social_brand_ids),
                    Advertisement.status.in_(
                        ("QUEUED", "PREPARING", "ACTIVATION_QUEUED", "ACTIVATING")
                    ),
                    Advertisement.next_at <= now(),
                )
                .order_by(Advertisement.next_at, Advertisement.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if not row:
                return False
            activation = row.status in {"ACTIVATION_QUEUED", "ACTIVATING"}
            if row.pending:
                row.status = "DELIVERY_REVIEW_REQUIRED" if activation else "REVIEW_REQUIRED"
                row.error_code = "AD_ACTIVATION_UNCERTAIN" if activation else "AD_WRITE_UNCERTAIN"
                if activation:
                    logger.error("meta_ad_delivery_review_required job=%s", row.id)
                row.next_at = None
                return True
            row.status = "ACTIVATING" if activation else "PREPARING"
            row.next_at = now() + LEASE
            job = row.id
        if activation:
            self.activate(job)
        else:
            self.advance(job)
        return True

    def activation_grant(self, db, row, ad):
        if not self.settings.meta_ads_delivery_enabled:
            raise DomainError("AD_DELIVERY_DISABLED", "Live ad delivery is disabled.", 403)
        authorization = row.approval["delivery"][-1]
        if authorization["activation_hash"] != approval_hash(row):
            raise DomainError("AD_APPROVAL_CHANGED", "Review the current ad configuration.", 409)
        if now() > datetime.fromisoformat(authorization["approved_at"]) + APPROVAL_TTL:
            raise DomainError("AD_APPROVAL_EXPIRED", "Review and authorize delivery again.", 409)
        ad.require_delivery_window(resume=bool(row.approval.get("first_live_at")))
        owner = Access(row.workspace_id, row.brand_id, authorization["session"])
        grant = grant_for(db, owner, ad.connection_id)
        self.meta.verify_assets(grant, ad)
        if resolve_release(db, row.brand_id, ad.render_id, lock=True, paid=True)[0] != row.release:
            raise DomainError("AD_VIDEO_CHANGED", "The approved video changed.", 409)
        return grant

    def activate(self, job):
        try:
            with self.factory.begin() as db:
                row = db.get(Advertisement, job, with_for_update=True)
                if row.status != "ACTIVATING" or row.pending:
                    return
                ad = AdConfiguration.model_validate(row.configuration)
                grant = self.activation_grant(db, row, ad)
                children = verify_delivery(self.meta, grant, ad, row.remote)
                if any(status not in {"ACTIVE", "PAUSED"} for status in children):
                    raise DomainError(
                        "AD_DELIVERY_CHANGED", "Verify the paused objects in Meta.", 409
                    )
                row.pending = "activation"
                row.next_at = now() + LEASE
            # Serialize emergency pause with writes and retain the checkpoint on a crash.
            with self.factory.begin() as db:
                row = db.get(Advertisement, job, with_for_update=True)
                if row.status != "ACTIVATING" or row.pending != "activation":
                    return
                grant = self.activation_grant(db, row, ad)
                for key, status in zip(("adset", "ad"), children, strict=True):
                    if status == "PAUSED":
                        self.meta.post(row.remote[key], grant, {"status": "ACTIVE"})
                if verify_delivery(self.meta, grant, ad, row.remote) != ("ACTIVE", "ACTIVE"):
                    raise DomainError(
                        "AD_DELIVERY_CHANGED", "Verify the paused objects in Meta.", 409
                    )
                # The campaign is the delivery gate. This is the only call that can begin delivery.
                self.meta.post(row.remote["campaign"], grant, {"status": "ACTIVE"})
                info = self.meta.read(
                    row.remote["campaign"], grant["token"], fields="configured_status"
                )
                if info.get("configured_status") != "ACTIVE":
                    raise DomainError(
                        "AD_ACTIVATION_UNCERTAIN", "Check delivery immediately in Meta.", 502
                    )
                if not row.approval.get("first_live_at"):
                    row.approval = {**row.approval, "first_live_at": now().isoformat()}
                row.status, row.pending, row.next_at, row.error_code = "ACTIVE", None, None, None
        except Exception as exc:
            with self.factory.begin() as db:
                row = db.get(Advertisement, job, with_for_update=True)
                if row.status == "ACTIVATING":
                    if row.pending:
                        logger.error("meta_ad_delivery_review_required job=%s", row.id)
                    row.status = "DELIVERY_REVIEW_REQUIRED" if row.pending else "PAUSED"
                    row.error_code = (
                        "AD_ACTIVATION_UNCERTAIN"
                        if row.pending
                        else getattr(exc, "code", "AD_CHECK_FAILED")
                    )
                    row.next_at = None

    def advance(self, job):
        wrote = False
        try:
            with self.factory.begin() as db:
                row = db.get(Advertisement, job, with_for_update=True)
                if row.status != "PREPARING" or row.pending:
                    return
                ad = AdConfiguration.model_validate(row.configuration)
                ad.require_future_start()
                owner = Access(row.workspace_id, row.brand_id, row.approval["session"])
                grant = grant_for(db, owner, ad.connection_id)
                self.meta.verify_assets(grant, ad)
                if (
                    resolve_release(db, row.brand_id, ad.render_id, lock=True, paid=True)[0]
                    != row.release
                ):
                    raise DomainError("AD_VIDEO_CHANGED", "The approved video changed.", 409)
                remote = dict(row.remote)
                stage = next((s for s in STAGES if s not in remote), None)
                if stage is None:
                    for key in PAUSED_STAGES:
                        info = self.meta.read(
                            remote[key], grant["token"], fields="configured_status"
                        )
                        if info.get("configured_status") != "PAUSED":
                            raise DomainError(
                                "AD_NOT_PAUSED", "Verify delivery state in Meta Ads Manager.", 409
                            )
                    row.status, row.error_code, row.next_at = "PAUSED", None, None
                    return
                if stage == "image":
                    video = self.meta.video_status(grant, remote["video"])
                    if video == "error":
                        raise DomainError(
                            "AD_VIDEO_REJECTED", "Meta could not process the video.", 422
                        )
                    if video == "processing":
                        if now() > row.created_at + timedelta(minutes=30):
                            raise DomainError(
                                "AD_VIDEO_TIMEOUT", "Review video processing in Meta.", 409
                            )
                        row.next_at = now() + WAIT
                        return
                row.pending, row.next_at = stage, now() + LEASE
                release = row.release
            name = f"Adjacent {job}"
            wrote = True
            remote_id = prepare_stage(
                self.meta, grant, ad, remote, stage, release, self.settings, name
            )
            with self.factory.begin() as db:
                row = db.get(Advertisement, job, with_for_update=True)
                if row.pending == stage:
                    row.remote = {**row.remote, stage: remote_id}
                    if row.status == "PREPARING":
                        row.pending, row.next_at, row.error_code = None, now(), None
        except DomainError as exc:
            # Check ambiguous writes in Ads Manager before repeating work.
            uncertain = (wrote and exc.code != "META_AD_REJECTED") or exc.code == "AD_NOT_PAUSED"
            with self.factory.begin() as db:
                row = db.get(Advertisement, job, with_for_update=True)
                if row.status == "PREPARING":
                    row.status = "REVIEW_REQUIRED" if uncertain or bool(row.remote) else "REJECTED"
                    row.error_code, row.next_at = exc.code, None
        except Exception as exc:
            logger.warning("meta_ad_worker_paused job=%s error=%s", job, type(exc).__name__)
            # Expire the checkpoint into review without repeating the reserved write.


def main():
    settings = get_settings()
    if not settings.meta_ads_enabled:
        return
    logging.basicConfig(level=settings.log_level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with httpx.Client(timeout=httpx.Timeout(120, connect=5), trust_env=False) as client:
        worker = AdWorker(get_factory(settings.database_url), Marketing(settings, client), settings)
        while True:
            try:
                if worker.run_once():
                    continue
            except Exception as exc:
                logger.warning("meta_ad_poll_failed error=%s", type(exc).__name__)
            sleep(settings.worker_poll_seconds)


if __name__ == "__main__":
    main()
