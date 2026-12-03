"""Token-protected media analysis, transcript history and private-reference upload."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.read_models import Page
from app.api.routes import authorize
from app.api.workflow_views import MediaRecord
from app.config import get_settings
from app.transcription.models import MediaAnalysis
from app.transcription.schemas import (
    AnalysisRecord,
    AnalysisRequest,
    TranscriptCorrection,
    TranscriptRecord,
)
from app.transcription.service import AnalysisService
from app.video.routes import BINARY_UPLOAD, DB, ingest_upload, private_media


def no_store(response: Response):
    """Keep dialogue and analysis metadata out of HTTP caches."""
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/v1",
    tags=["Transcription"],
    dependencies=[Depends(private_media), Depends(authorize), Depends(no_store)],
)
ANALYSES = "/brands/{brand_id}/media/{asset_id}/analyses"


@router.post(
    "/brands/{brand_id}/media/references",
    status_code=201,
    openapi_extra=BINARY_UPLOAD,
    responses={201: {"model": MediaRecord}},
)
async def upload_reference(
    brand_id: UUID,
    request: Request,
    session: DB,
    confirm_rights: bool,
    description: Annotated[str, Query(max_length=500)] = "",
    tags: Annotated[str, Query(max_length=500)] = "",
):
    """Store a private reference that the existing rendering path cannot select."""
    return await ingest_upload(
        brand_id,
        request,
        session,
        "BACKGROUND",
        confirm_rights,
        description,
        tags,
        private_reference=True,
    )


@router.post(ANALYSES, status_code=202, response_model=AnalysisRecord)
def queue_analysis(
    brand_id: UUID, asset_id: UUID, request: AnalysisRequest, session: DB, response: Response
):
    """Queue transcription of the original video, then return its polling location."""
    service = AnalysisService(session, get_settings())
    row = service.enqueue(brand_id, asset_id, request)
    response.headers["Location"] = (
        router.prefix + ANALYSES.format(brand_id=brand_id, asset_id=asset_id) + f"/{row.id}"
    )
    return service.status(service.asset(brand_id, asset_id), row)


@router.get(ANALYSES, response_model=Page[AnalysisRecord])
def list_analyses(
    brand_id: UUID,
    asset_id: UUID,
    session: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List recent analysis requests without returning any dialogue."""
    service = AnalysisService(session, get_settings())
    asset = service.asset(brand_id, asset_id)
    rows = session.scalars(
        service.query(asset)
        .order_by(MediaAnalysis.created_at.desc(), MediaAnalysis.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return {"items": [service.status(asset, row) for row in rows], "offset": offset, "limit": limit}


@router.get(ANALYSES + "/{analysis_id}", response_model=AnalysisRecord)
def get_analysis(brand_id: UUID, asset_id: UUID, analysis_id: UUID, session: DB):
    """Read one job's status and safe processing details."""
    service = AnalysisService(session, get_settings())
    asset = service.asset(brand_id, asset_id)
    return service.status(asset, service.find(asset, analysis_id))


@router.get(ANALYSES + "/{analysis_id}/transcript", response_model=TranscriptRecord)
def get_transcript(
    brand_id: UUID,
    asset_id: UUID,
    analysis_id: UUID,
    session: DB,
    revision: Annotated[int | None, Query(ge=1)] = None,
):
    """Return the latest or a pinned transcript revision for private review."""
    service = AnalysisService(session, get_settings())
    asset = service.asset(brand_id, asset_id)
    return service.transcript(asset, service.find(asset, analysis_id), revision)


@router.patch(ANALYSES + "/{analysis_id}/transcript", response_model=TranscriptRecord)
def correct_transcript(
    brand_id: UUID,
    asset_id: UUID,
    analysis_id: UUID,
    request: TranscriptCorrection,
    session: DB,
    response: Response,
):
    """Correct text, optionally reserving one authorized refresh in the same transaction."""
    settings = get_settings()
    service = AnalysisService(session, settings)
    asset = service.asset(brand_id, asset_id)
    if request.refresh_understanding_id is None:
        return service.correct(asset, analysis_id, request)

    from app.errors import DomainError
    from app.media_understanding.routes import analysis_url
    from app.media_understanding.schemas import Consent
    from app.media_understanding.service import UnderstandingService

    understanding = UnderstandingService(session, settings)
    prior = understanding.job(asset, request.refresh_understanding_id)
    if prior.transcript_analysis_id != analysis_id:
        raise DomainError(
            "MOMENT_REFRESH_UNAVAILABLE", "Choose the analysis using this transcript", 409
        )
    corrected = service.correct(asset, analysis_id, request, commit=False)
    job = understanding.refresh(
        asset,
        prior,
        Consent(
            allow_plan_inference=True,
            allow_frame_transfer=True,
            allow_dialogue_transfer=True,
        ),
    )
    session.commit()
    response.headers["Link"] = f'<{analysis_url(brand_id, asset_id, job.id)}>; rel="moment-refresh"'
    return corrected
