"""Bearer-protected media understanding, evidence viewing and search endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.api.read_models import Page
from app.api.routes import authorize
from app.config import get_settings
from app.creative.service import require
from app.errors import DomainError
from app.media_understanding.schemas import (
    Consent,
    MomentCorrection,
    MomentRecord,
    UnderstandingRecord,
    UnderstandRequest,
)
from app.media_understanding.service import UnderstandingService, frame_key
from app.models import Brand
from app.transcription.routes import no_store
from app.video.routes import DB, object_response, private_media

router = APIRouter(
    prefix="/v1",
    tags=["Media understanding"],
    dependencies=[Depends(private_media), Depends(authorize), Depends(no_store)],
)
BASE = "/brands/{brand_id}/media/{asset_id}/understandings"
JOB = BASE + "/{understanding_id}"


def analysis_url(brand_id, asset_id, job_id):
    """Return the private polling location without storage keys."""
    return router.prefix + JOB.format(brand_id=brand_id, asset_id=asset_id, understanding_id=job_id)


def load(session, brand_id, asset_id, understanding_id, *, lock=False):
    """Resolve evidence through an authorized brand and original media asset."""
    service = UnderstandingService(session, get_settings())
    asset = service.transcripts.asset(brand_id, asset_id)
    return service, asset, service.job(asset, understanding_id, lock=lock)


@router.post(BASE, status_code=202, response_model=UnderstandingRecord)
def queue_understanding(
    brand_id: UUID,
    asset_id: UUID,
    request: UnderstandRequest,
    session: DB,
    response: Response,
):
    """Queue deterministic sampling and optionally authorize a bounded plan-model analysis."""
    service = UnderstandingService(session, get_settings())
    asset = service.transcripts.asset(brand_id, asset_id)
    row = service.enqueue(asset, request)
    session.commit()
    response.headers["Location"] = analysis_url(brand_id, asset_id, row.id)
    return service.status(asset, row)


@router.post(JOB + "/refresh", status_code=202, response_model=UnderstandingRecord)
def refresh_understanding(
    brand_id: UUID,
    asset_id: UUID,
    understanding_id: UUID,
    request: Consent,
    session: DB,
    response: Response,
):
    """Refresh moments affected by transcript changes with at most one joint model call."""
    service, asset, prior = load(session, brand_id, asset_id, understanding_id)
    row = service.refresh(asset, prior, request)
    session.commit()
    response.headers["Location"] = analysis_url(brand_id, asset_id, row.id)
    return service.status(asset, row)


@router.get(JOB, response_model=UnderstandingRecord)
def get_understanding(brand_id: UUID, asset_id: UUID, understanding_id: UUID, session: DB):
    """Read analysis provenance, status, observations and usage."""
    service, asset, row = load(session, brand_id, asset_id, understanding_id)
    return service.status(asset, row)


@router.get(JOB + "/frames/{frame_id}")
def get_evidence_frame(
    brand_id: UUID,
    asset_id: UUID,
    understanding_id: UUID,
    frame_id: str,
    session: DB,
):
    """Serve only a private JPEG listed in the job's frame manifest."""
    service, asset, row = load(session, brand_id, asset_id, understanding_id)
    visual = service.visual(asset, row)
    if visual is None or not any(frame["id"] == frame_id for frame in visual.frames):
        raise DomainError("EVIDENCE_FRAME_NOT_FOUND", "Evidence frame not found", 404)
    return object_response(frame_key(visual, frame_id), "image/jpeg")


@router.get(JOB + "/moments", response_model=list[MomentRecord])
def list_moments(
    brand_id: UUID,
    asset_id: UUID,
    understanding_id: UUID,
    session: DB,
    revision: Annotated[int | None, Query(ge=1)] = None,
):
    """Read the current or an earlier card revision for this analysis."""
    service, _, row = load(session, brand_id, asset_id, understanding_id)
    return [service.card_record(row, card) for card in service.cards(row, revision)]


@router.patch(JOB + "/moments/{key}", response_model=MomentRecord)
def correct_moment(
    brand_id: UUID,
    asset_id: UUID,
    understanding_id: UUID,
    key: str,
    request: MomentCorrection,
    session: DB,
):
    """Save a human correction, checking the original frames and dialogue references."""
    service, asset, row = load(session, brand_id, asset_id, understanding_id, lock=True)
    return service.correct(asset, row, key, request)


@router.get("/brands/{brand_id}/media/moments/search", response_model=Page[MomentRecord])
def search_moments(
    brand_id: UUID,
    q: Annotated[str, Query(min_length=1, max_length=160)],
    session: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Search the latest non-stale card revision of each available asset in the brand."""
    require(session, Brand, brand_id)
    items = UnderstandingService(session, get_settings()).search(brand_id, q, limit, offset)
    return {"items": items, "limit": limit, "offset": offset}
