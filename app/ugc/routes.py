from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.routes import DB, authorize
from app.config import get_settings
from app.creative.service import require
from app.errors import DomainError
from app.media_library.schemas import Permissions
from app.models import Brand
from app.video.models import MediaAsset
from app.video.routes import object_response, private_media

from .adapt import Adapt, enabled, queue, status
from .evidence import analysis
from .library import Asset, Moment, ingest
from .planner import Draft, check, create, options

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
                hook=plan["hook"],
                seconds=plan["duration_ms"] // 1000,
                commercial=run.inputs["intended_use"] == "COMMERCIAL",
                revision=row.revision,
                **{media.selection["kind"]: media.asset_id for media in pinned_media(session, row)},
            )
        )
    return result
