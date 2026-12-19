from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from sqlalchemy import select

from app.api.routes import DB, authorize
from app.config import get_settings
from app.creative.models import Campaign
from app.creative.service import require
from app.errors import DomainError
from app.media_library.schemas import Permissions, Record
from app.models import Brand, Profile, now
from app.video.models import MediaAsset
from app.video.routes import object_response, private_media

from . import live
from .adapt import Adapt, enabled, queue, status
from .evidence import analysis
from .hooks import observed_categories, structures, suggestions
from .library import Asset, Moment, ingest, valid_grant
from .library import authorize as authorize_inputs
from .matching import assess, context_for
from .models import Creator, Generation
from .planner import Draft, check, create, options
from .providers import Request as GenerationRequest
from .ranking import priors

router = APIRouter(
    prefix="/v1/brands/{brand_id}/ugc", dependencies=[Depends(private_media), Depends(authorize)]
)


@router.post("/hooks")
def submit_hooks(brand_id: UUID, body: Adapt, session: DB):
    return queue(session, get_settings(), brand_id, body)


@router.get("/hooks/{uid}")
def hook_status(brand_id: UUID, uid: UUID, session: DB):
    from app.creative.engine.models import CreativeRun
    from app.creative.engine.routes import require_workspace

    run = require(session, CreativeRun, uid)
    require_workspace(run, get_settings())
    check(run.brand_id == brand_id, "Hook batch unavailable")
    return status(session, run)


@router.get("")
def gallery(brand_id: UUID, session: DB, campaign: UUID | None = None, commercial: bool = False):
    return [
        {
            k: v
            for k, v in item.items()
            if k
            in (
                "asset_id",
                "kind",
                "moment",
                "available",
                "start",
                "cta",
                "name",
                "portrait",
                "hooks",
                "preview",
                "creator",
                "recommended",
            )
        }
        | {"adapt_enabled": bool(enabled(get_settings()))}
        for item in options(session, get_settings(), brand_id, campaign, commercial)
    ]


@router.get("/media/{uid}")
def preview(
    brand_id: UUID,
    uid: UUID,
    session: DB,
    request: Request,
    campaign: UUID | None = None,
    commercial: bool = False,
):
    require(session, Brand, brand_id)
    extra = input_preview(session, get_settings(), brand_id, uid)
    if isinstance(extra, MediaAsset):
        record = analysis(session, extra)
        if record and record.diagnostics.get("preview_key"):
            return object_response(
                record.diagnostics["preview_key"], "video/mp4", request.headers.get("range")
            )
    elif extra is not None:
        return extra
    for item in options(session, get_settings(), brand_id, campaign, commercial):
        if item.get("portrait") == str(uid) or item["asset_id"] == str(uid) and item["preview"]:
            row = require(session, MediaAsset, uid)
            if row.media_type == "IMAGE":
                return object_response(row.thumbnail_key, "image/jpeg")
            evidence = analysis(session, row)
            key = evidence.diagnostics.get("preview_key") if evidence else None
            if key:
                return object_response(key, "video/mp4", request.headers.get("range"))
    raise DomainError("NOT_FOUND", "Preview unavailable", 404)


@router.post("")
def draft(brand_id: UUID, body: Draft, session: DB):
    uid = create(session, get_settings(), brand_id, body)
    session.commit()
    return {"id": uid}


@router.post("/demo")
async def upload_demo(
    brand_id: UUID,
    session: DB,
    request: Request,
    feature: str = Query(min_length=2, max_length=70),
    activity: str = Query(min_length=2, max_length=80),
    problem: str = Query(min_length=2, max_length=80),
    benefit: str = Query(max_length=100),
    owned: bool = False,
    commercial: bool = False,
    start_ms: int = Query(0, ge=0),
    end_ms: int | None = Query(None, gt=0),
):
    require(session, Brand, brand_id)
    check(owned, "Confirm recording ownership")
    config = get_settings()
    with TemporaryDirectory() as folder:
        path = Path(folder) / "capture"
        with path.open("wb") as output:
            async for part in request.stream():
                if output.tell() + len(part) > config.media_max_bytes:
                    raise DomainError("MEDIA_SIZE", "Recording exceeds upload limit", 413)
                output.write(part)
        rights = Permissions(
            analyze_visual=True,
            license_reference="Owner attestation " + str(brand_id),
            private_draft=True,
            commercial_picture=commercial,
            customer_preview=True,
            workspace_ids=[config.creative_workspace_id] if config.creative_workspace_id else [],
        )
        try:
            row = ingest(
                session,
                config,
                Asset(
                    path=path,
                    kind="demo",
                    source="Owner upload",
                    rights=rights,
                    moment=Moment(
                        feature=feature,
                        activity=activity,
                        problem=problem,
                        benefit=benefit,
                        angles=[problem, benefit],
                        start_ms=start_ms,
                        end_ms=end_ms,
                    ),
                ),
                brand_id,
            )
        except ValueError as exc:
            raise DomainError(
                "UGC_RANGE", "Check the recording labels and time range", 422
            ) from exc
    session.commit()
    return {"id": row.id}


@router.get("/drafts/{run_id}")
def draft_sources(brand_id: UUID, run_id: UUID, session: DB):
    """Restore saved selections without exposing raw object keys or generation settings."""
    from sqlalchemy import select

    from app.creative.engine.models import CreativePlanRevision, CreativeRun
    from app.creative.engine.routes import require_workspace
    from app.video.layered import pinned_media

    run = require(session, CreativeRun, run_id)
    require_workspace(run, get_settings())
    check(run.brand_id == brand_id, "Draft unavailable")
    if not run.inputs.get("ugc"):
        return []
    result = []
    for row in session.scalars(
        select(CreativePlanRevision)
        .filter_by(run_id=run.id)
        .order_by(CreativePlanRevision.created_at.desc())
        .limit(25)
    ):
        plan = row.payload["plan"]
        result.append(
            dict(
                caption_y=row.payload.get("caption_y"),
                style=row.payload.get("style"),
                manual_demo=run.inputs.get("manual_demo", False),
                supporting=run.inputs.get("supporting"),
                hook=plan["hook"],
                opening=run.inputs.get("opening"),
                clip_offset=run.inputs.get("clip_offset", 0),
                demo_offset=run.inputs.get("demo_offset", 0),
                seconds=plan["duration_ms"] // 1000,
                commercial=run.inputs["intended_use"] == "COMMERCIAL",
                revision=row.revision,
                **{media.selection["kind"]: media.asset_id for media in pinned_media(session, row)},
            )
        )
    return result


@router.get("/openings")
def openings(brand_id: UUID, session: DB, campaign: UUID | None = None):
    require(session, Brand, brand_id)
    c = get_settings()
    people = []
    refs = []
    history = []
    if live.enabled(c):
        for person in session.scalars(select(Creator).filter_by(state="active")):
            photo = session.get(MediaAsset, UUID(person.data["portraits"][0]))
            if live.allowed(photo, c):
                people.append(dict(id=person.key, name=person.data["name"], portrait=photo.id))
        for row in session.scalars(select(MediaAsset).filter_by(purpose="UGC_REFERENCE")):
            card = row.details["ugc"]
            if live.allowed(row, c) and card["replacement_authorized"]:
                m = card["moment"]
                duration = (m.get("end_ms") or int(row.details["duration_seconds"] * 1000)) - m[
                    "start_ms"
                ]
                if 2000 <= duration <= 45000 and analysis(session, row):
                    refs.append(
                        dict(
                            id=row.id,
                            activity=m["activity"],
                            expression=m["expression"],
                            moment=m,
                            available=duration,
                        )
                    )
        profile = session.get(Profile, brand_id)
        if profile and refs:
            record = require(session, Campaign, campaign) if campaign else None
            check(not record or record.brand_id == brand_id, "Campaign unavailable")
            ctx = context_for(profile, record.brief if record else {}, session.get(Brand, brand_id))
            workspace = str(c.creative_workspace_id)
            prior = priors(session, ctx, brand_id, workspace)
            feedback = observed_categories(session, brand_id, workspace, ctx)
            pool = structures(session)
            for ref in refs:
                match = assess(
                    ref,
                    None,
                    ctx,
                    0,
                    min(c.ugc_hook_duration_seconds, ref["available"] // 1000),
                )
                ref["rank"] = match["total"] if match else -100
                if match:
                    choices, _ = suggestions(
                        session, ctx, match, ref["moment"], {}, feedback, pool, prior
                    )
                    ref["hooks"] = list(choices)
                    ref["angles"] = {line: v["category"] for line, v in choices.items()}

            refs.sort(key=lambda r: r["rank"], reverse=True)
    for ref in refs:
        ref.pop("moment")
    if c.creative_workspace_id:
        for job in session.scalars(
            live.jobs(session, c)
            .where(Generation.data["brand"].astext == str(brand_id))
            .order_by(Generation.updated.desc())
        ):
            d = job.data
            history.append(
                dict(
                    key=job.key,
                    status=job.status,
                    creator=d["request"]["creator"],
                    reference=d["request"]["reference"],
                    asset=d.get("asset"),
                    cost=d["estimated_cents"],
                )
            )
    return dict(
        people=people, references=refs, history=history, seconds=c.ugc_hook_duration_seconds
    )


class Direction(Record):
    creator: str
    reference: UUID
    seconds: int = Field(ge=2, le=45)
    confirm: str | None = None


@router.post("/openings")
def estimate(brand_id: UUID, session: DB, body: Direction):
    require(session, Brand, brand_id)
    c = get_settings()
    try:
        req, price = live.direction(session, c, body.creator, body.reference, body.seconds)
        quote = live.quote_for(session, c, brand_id, req, price)
        if not body.confirm:
            existing = next(
                (
                    item["asset_id"]
                    for item in options(session, c, brand_id)
                    if item.get("creator") == req.creator
                    and item["preview"]
                    and item["available"] >= body.seconds * 1000
                    and session.get(Generation, item["job"]).data["request"].get("reference")
                    == str(body.reference)
                ),
                None,
            )
            return dict(
                quote=quote,
                cents=price,
                seconds=req.seconds,
                existing=existing,
                input_cents=price - req.seconds * c.ugc_output_cents_per_second,
            )
        row = live.reserve(session, c, brand_id, req, price, body.confirm)
        key = row.key
        session.commit()
        return dict(key=key)
    except ValueError as exc:
        raise DomainError(
            "OPENING_UNAVAILABLE",
            "Check the performance, approved settings and generation budget.",
            422,
        ) from exc


class Decision(Record):
    key: str
    action: Literal["accept", "reject", "cancel"]


@router.post("/decision")
def decide(brand_id: UUID, session: DB, body: Decision):
    c = get_settings()
    row = session.scalar(live.jobs(session, c).filter_by(key=body.key).with_for_update())
    check(row and row.data["brand"] == str(brand_id), "Opening unavailable")
    if body.action == "cancel":
        check(row.status in ("IN_QUEUE", "IN_PROGRESS"), "Check current progress")
        live.update(row, "CANCELLING", due=0)
    else:
        check(row.status == "REVIEW", "Check current progress")
        live.update(
            row, "ACCEPTED" if body.action == "accept" else "REJECTED", reviewed=now().isoformat()
        )
    session.commit()
    return {"ok": True}


def input_preview(db, c, brand, uid):
    if not c.creative_workspace_id:
        return
    asset = db.get(MediaAsset, uid)
    if not asset:
        return
    if (
        asset.purpose in ("UGC_PORTRAIT", "UGC_REFERENCE")
        and live.enabled(c)
        and live.allowed(asset, c)
    ):
        if asset.purpose == "UGC_PORTRAIT":
            if any(
                str(uid) == p.data["portraits"][0]
                for p in db.scalars(select(Creator).filter_by(state="active"))
            ):
                return object_response(asset.thumbnail_key, "image/jpeg")
        elif asset.details["ugc"]["replacement_authorized"]:
            return asset
    if (
        asset.brand_id == brand
        and asset.purpose == "UGC_FOOTAGE"
        and valid_grant(asset, live.scope(c))
        and asset.permissions.get("customer_preview")
    ):
        row = db.scalar(
            live.jobs(db, c)
            .filter_by(status="REVIEW")
            .where(Generation.data["asset"].astext == str(uid))
        )
        if row and row.data["brand"] == str(brand):
            try:
                authorize_inputs(
                    db, GenerationRequest.model_validate(row.data["request"]), live.scope(c)
                )
            except ValueError:
                return
            return asset
