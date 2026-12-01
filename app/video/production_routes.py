"""Asynchronous media preparation and rendering for approved concepts."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field, StrictBool, model_validator
from sqlalchemy import select

from app.api.read_models import Page
from app.api.routes import authorize
from app.api.workflow_views import WORKSPACE_WORKFLOW, WorkflowJob
from app.config import get_settings
from app.creative.models import CreativeConcept
from app.creative.service import require
from app.schemas import Schema
from app.video.models import ProductionJob
from app.video.production import ProductionService, production_view
from app.video.routes import DB, private_media
from app.video.schemas import CaptionStyle

router = APIRouter(
    prefix="/v1",
    tags=[WORKSPACE_WORKFLOW],
    dependencies=[Depends(private_media), Depends(authorize)],
)


class ProductionRequest(Schema):
    expected_concept_revision: int = Field(ge=1)
    confirm_media_use: StrictBool


class AppearanceChanges(Schema):
    style: CaptionStyle | None = None
    fit: Literal["cover", "contain"] | None = None


class ProductionRegenerate(Schema):
    mode: Literal["APPEARANCE", "ALTERNATIVE", "RETRY"]
    changes: AppearanceChanges | None = None
    source_render_id: UUID | None = None

    @model_validator(mode="after")
    def check_changes(self):
        changes = self.changes and self.changes.model_dump(exclude_none=True)
        if bool(changes) != (self.mode == "APPEARANCE"):
            raise ValueError("Supply appearance changes only when applying a new appearance")
        if self.source_render_id and self.mode != "ALTERNATIVE":
            raise ValueError("Choose a source render only when replacing its background")
        return self


class ProductionRecord(WorkflowJob):
    parent_id: UUID | None
    brand_id: UUID
    campaign_id: UUID
    concept_id: UUID
    concept_revision: int
    status: Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED"]
    stage: Literal[
        "QUEUED",
        "MEDIA_PLANNING",
        "MEDIA_DISCOVERY",
        "MEDIA_ACQUISITION",
        "COMPILING",
        "RENDER_QUEUED",
        "RENDERING",
        "VALIDATING",
        "SUCCEEDED",
        "FAILED",
    ]
    video_spec_id: UUID | None
    render_job_id: UUID | None


@router.get("/concepts/{concept_id}/productions", response_model=Page[ProductionRecord])
def list_productions(
    concept_id: UUID,
    session: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    require(session, CreativeConcept, concept_id)
    jobs = session.scalars(
        select(ProductionJob)
        .where(ProductionJob.concept_id == concept_id)
        .order_by(ProductionJob.created_at.desc(), ProductionJob.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return {
        "items": [production_view(job, session) for job in jobs],
        "limit": limit,
        "offset": offset,
    }


@router.post("/concepts/{concept_id}/productions", response_model=ProductionRecord, status_code=202)
def create_production(concept_id: UUID, request: ProductionRequest, session: DB):
    return production_view(
        ProductionService(session, get_settings()).create(concept_id, request), session
    )


@router.get("/productions/{job_id}", response_model=ProductionRecord)
def get_production(job_id: UUID, session: DB):
    return production_view(require(session, ProductionJob, job_id), session)


@router.post("/productions/{job_id}/regenerate", response_model=ProductionRecord, status_code=202)
def regenerate_production(job_id: UUID, request: ProductionRegenerate, session: DB):
    return production_view(
        ProductionService(session, get_settings()).regenerate(job_id, request), session
    )
