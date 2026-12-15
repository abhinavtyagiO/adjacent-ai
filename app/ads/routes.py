"""Brand-scoped preview, paused preparation and advertisement status."""

import hashlib
import json
from datetime import datetime
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.ads.configuration import AdConfiguration
from app.ads.delivery import approval_hash, isolated_tree
from app.ads.meta import Marketing
from app.ads.models import Advertisement
from app.api.routes import DB, authorize
from app.config import get_settings
from app.errors import DomainError
from app.models import now
from app.social.meta import safe_text
from app.social.releases import resolve_release
from app.social.routes import Owner, context, existing, private_response
from app.social.security import unseal

router = APIRouter(
    prefix="/v1/brands/{brand_id}/social/ads",
    tags=["workspace-workflow"],
    dependencies=[Depends(authorize), Depends(private_response)],
)


class Preparation(AdConfiguration):
    request_id: UUID
    approved: Literal[True]
    standard_category_confirmed: Literal[True]


class AdView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: str
    configuration: AdConfiguration
    remote: dict[str, str]
    error_code: str | None
    created_at: datetime
    configuration_hash: str
    activation_hash: str


def view(row):
    return AdView(
        id=row.id,
        status=row.status,
        configuration=row.configuration,
        remote=row.remote,
        error_code=row.error_code,
        created_at=row.created_at,
        configuration_hash=row.configuration_hash,
        activation_hash=approval_hash(row),
    )


def require_enabled():
    if not get_settings().meta_ads_enabled:
        raise DomainError("ADS_DISABLED", "Meta Ads preparation is disabled.", 503)


def grant_for(db, owner, connection_id):
    row = existing(db, owner, connection_id)
    if row.status != "CONNECTED" or (row.expires_at and row.expires_at <= now()):
        raise DomainError("AD_RECONNECT", "Reconnect Meta to verify advertising access.", 403)
    return unseal(context(row), row.credential)


def rows_for(owner):
    return select(Advertisement).where(
        Advertisement.brand_id == owner.brand, Advertisement.workspace_id == owner.workspace
    )


@router.get("/assets")
def ad_assets(connection_id: UUID, owner: Owner, db: DB):
    require_enabled()
    grant = grant_for(db, owner, connection_id)
    with httpx.Client(timeout=httpx.Timeout(8, connect=4), trust_env=False) as client:
        return Marketing(get_settings(), client).assets(grant)


@router.get("/eligibility/{render_id}")
def ad_eligibility(render_id: UUID, owner: Owner, db: DB):
    require_enabled()
    resolve_release(db, owner.brand, render_id, paid=True)
    return {"ready": True, "objectives": get_settings().meta_ads_objectives}


@router.get("/delivery-access")
def delivery_access(owner: Owner):
    settings = get_settings()
    return {
        "preparation_enabled": settings.meta_ads_enabled,
        "enabled": settings.meta_ads_enabled and settings.meta_ads_delivery_enabled,
    }


@router.get("")
def list_ads(owner: Owner, db: DB) -> list[AdView]:
    return [
        view(row)
        for row in db.scalars(rows_for(owner).order_by(Advertisement.created_at.desc()).limit(100))
    ]


@router.post("", status_code=202)
def prepare_ad(body: Preparation, owner: Owner, db: DB) -> AdView:
    require_enabled()
    configuration = AdConfiguration.model_validate(
        body.model_dump(exclude={"request_id", "approved", "standard_category_confirmed"})
    )
    payload = configuration.model_dump(mode="json")
    saved = db.scalar(rows_for(owner).where(Advertisement.request_id == body.request_id))
    if saved:
        if saved.configuration != payload:
            raise DomainError(
                "AD_REQUEST_CHANGED", "This approval belongs to another configuration.", 409
            )
        return view(saved)
    if configuration.objective not in get_settings().meta_ads_objectives:
        raise DomainError(
            "AD_OBJECTIVE_UNAVAILABLE", "This objective is not enabled for verification.", 422
        )
    configuration.require_future_start()
    release, _ = resolve_release(db, owner.brand, configuration.render_id, paid=True)
    grant_for(db, owner, configuration.connection_id)
    dedup = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    row = Advertisement(
        workspace_id=owner.workspace,
        brand_id=owner.brand,
        request_id=body.request_id,
        configuration_hash=dedup,
        configuration=payload,
        release=release,
        remote={},
        status="QUEUED",
        created_at=now(),
        next_at=now(),
        approval={
            "session": owner.session,
            "approved_at": now().isoformat(),
            "purpose": "prepare_paused",
            "standard_category_confirmed": True,
        },
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        saved = db.scalar(rows_for(owner).where(Advertisement.request_id == body.request_id))
        if saved and saved.configuration == payload:
            return view(saved)
        raise DomainError(
            "AD_DUPLICATE", "This configuration already has a preparation record.", 409
        ) from None
    return view(row)


def get_ad(owner, db, advertisement_id):
    row = db.scalar(rows_for(owner).where(Advertisement.id == advertisement_id))
    if row is None or not {"campaign", "adset", "ad"}.intersection(row.remote):
        raise DomainError("AD_NOT_FOUND", "The Meta advertisement is unavailable.", 404)
    configuration = AdConfiguration.model_validate(row.configuration)
    return row, grant_for(db, owner, configuration.connection_id)


@router.get("/{advertisement_id}/delivery")
def delivery(advertisement_id: UUID, owner: Owner, db: DB):
    row, grant = get_ad(owner, db, advertisement_id)
    with httpx.Client(timeout=httpx.Timeout(8, connect=4), trust_env=False) as client:
        meta = Marketing(get_settings(), client)
        states = {}
        for key in ("campaign", "adset", "ad"):
            try:
                if key not in row.remote:
                    states[key] = {
                        "configured_status": "NOT_CREATED",
                        "effective_status": "NOT_CREATED",
                    }
                    continue
                data = meta.read(
                    row.remote[key], grant["token"], fields="configured_status,effective_status"
                )
                states[key] = {
                    name: safe_text(data.get(name), 40)
                    for name in ("configured_status", "effective_status")
                }
            except DomainError:
                states[key] = {"configured_status": "UNKNOWN", "effective_status": "UNKNOWN"}
        spend = None
        if "ad" in row.remote:
            try:
                spend = meta.read(
                    f"{row.remote['ad']}/insights",
                    grant["token"],
                    fields="spend,account_currency",
                    date_preset="maximum",
                ).get("data")
            except DomainError:
                pass

    report = spend[0] if isinstance(spend, list) and spend and isinstance(spend[0], dict) else {}
    return {
        **states["ad"],
        "levels": states,
        "pause": row.approval.get("pause"),
        "spend": safe_text(report.get("spend"), 30) or None,
        "currency": safe_text(report.get("account_currency"), 3) or None,
    }


@router.post("/{advertisement_id}/pause")
def pause_ad(advertisement_id: UUID, owner: Owner, db: DB):
    lookup = rows_for(owner).where(Advertisement.id == advertisement_id).with_for_update()
    row = db.scalar(lookup)
    if row is None or "ad" not in row.remote:
        raise DomainError("AD_NOT_FOUND", "The Meta advertisement is unavailable.", 404)
    prior = (
        row.approval.get("pause")
        if row.error_code
        in {
            "AD_PAUSE_UNCONFIRMED",
            "AD_CAMPAIGN_NOT_ISOLATED",
        }
        else None
    )
    # Commit the hold before making any provider writes. A crash cannot leave activation queued.
    pause = {
        "requested_at": now().isoformat(),
        "previous_status": prior["previous_status"] if prior else row.status,
        "previous_error": prior["previous_error"] if prior else row.error_code,
        "ad": "UNKNOWN",
        "campaign": "UNKNOWN",
        "isolated": None,
    }
    row.approval = {**row.approval, "pause": pause}
    row.status, row.pending, row.next_at = "DELIVERY_REVIEW_REQUIRED", "pause", None
    row.error_code = "AD_PAUSE_UNCONFIRMED"
    db.commit()

    row = db.scalar(lookup.execution_options(populate_existing=True))
    if row.pending != "pause" or row.approval["pause"] != pause:
        return view(row)
    configuration = AdConfiguration.model_validate(row.configuration)
    grant = grant_for(db, owner, configuration.connection_id)
    with httpx.Client(timeout=httpx.Timeout(8, connect=4), trust_env=False) as client:
        meta = Marketing(get_settings(), client)
        try:
            meta.post(row.remote["ad"], grant, {"status": "PAUSED"})
        except DomainError:
            # A lost response can still mean Meta applied the pause.
            pass
        if {"campaign", "adset"} <= row.remote.keys():
            try:
                pause["isolated"] = isolated_tree(meta, grant, row.remote)
                if pause["isolated"]:
                    meta.post(row.remote["campaign"], grant, {"status": "PAUSED"})
            except DomainError:
                pass
        for key in ("ad", "campaign"):
            if key in row.remote:
                try:
                    result = meta.read(row.remote[key], grant["token"], fields="configured_status")
                    pause[key] = safe_text(result.get("configured_status"), 40) or "UNKNOWN"
                except DomainError:
                    pass
    row.approval = {**row.approval, "pause": pause}
    row.pending = None
    if pause["ad"] == pause["campaign"] == "PAUSED" and pause["isolated"]:
        if pause["previous_status"] in {"PAUSED", "ACTIVE", "ACTIVATION_QUEUED", "ACTIVATING"}:
            row.status, row.error_code = "PAUSED", None
        else:
            row.error_code = pause["previous_error"] or "AD_DELIVERY_CHANGED"
    elif pause["ad"] == "PAUSED" and pause["isolated"] is False:
        row.error_code = "AD_CAMPAIGN_NOT_ISOLATED"
    db.commit()
    return view(row)


class DeliveryAuthorization(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    activation_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved: Literal[True]


@router.post("/{advertisement_id}/activate", status_code=202)
def activate_ad(
    advertisement_id: UUID, body: DeliveryAuthorization, owner: Owner, db: DB
) -> AdView:
    require_enabled()
    if not get_settings().meta_ads_delivery_enabled:
        raise DomainError("AD_DELIVERY_DISABLED", "Live ad delivery is disabled.", 403)
    row = db.scalar(rows_for(owner).where(Advertisement.id == advertisement_id).with_for_update())
    if row is None:
        raise DomainError("AD_NOT_FOUND", "The Meta advertisement is unavailable.", 404)
    if approval_hash(row) != body.activation_hash:
        raise DomainError("AD_APPROVAL_CHANGED", "Review the current ad configuration.", 409)
    previous = row.approval.get("delivery", [])
    if any(a["request_id"] == str(body.request_id) for a in previous):
        return view(row)
    if row.status != "PAUSED" or row.pending:
        raise DomainError(
            "AD_DELIVERY_UNAVAILABLE", "Resolve the current delivery state first.", 409
        )
    if not {"campaign", "adset", "ad", "creative", "video", "image"} <= row.remote.keys():
        raise DomainError("AD_DELIVERY_UNAVAILABLE", "Finish preparing the paused ad first.", 409)
    configuration = AdConfiguration.model_validate(row.configuration)
    configuration.require_delivery_window(resume=bool(row.approval.get("first_live_at")))
    grant_for(db, owner, configuration.connection_id)
    row.approval = {
        **row.approval,
        "delivery": [
            *previous,
            {
                "request_id": str(body.request_id),
                "activation_hash": body.activation_hash,
                "session": owner.session,
                "approved_at": now().isoformat(),
            },
        ],
    }
    row.status, row.next_at = "ACTIVATION_QUEUED", now()
    db.commit()
    return view(row)
