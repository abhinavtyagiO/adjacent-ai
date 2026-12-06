"""Inputs for trusted operator imports and searches."""

from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Permissions(Record):
    """Keep private processing, model transfer, and publishing independently approved."""

    analyze_visual: StrictBool = False
    analyze_audio: StrictBool = False
    store_dialogue: StrictBool = False
    transfer_frames: StrictBool = False
    transfer_dialogue: StrictBool = False
    private_draft: StrictBool = False
    private_audio: StrictBool = False
    private_dialogue: StrictBool = False
    private_authorization_ref: str | None = Field(None, min_length=1, max_length=1000)
    customer_preview: StrictBool = False
    commercial_picture: StrictBool = False
    commercial_audio: StrictBool = False
    commercial_dialogue: StrictBool = False
    license_reference: str | None = Field(None, min_length=1, max_length=1000)
    reviewed_by: str | None = Field(None, min_length=1, max_length=160)
    valid_from: date | None = None
    valid_until: date | None = None
    territories: list[str] = Field(default_factory=list, max_length=100)
    channels: list[str] = Field(default_factory=list, max_length=30)
    workspace_ids: list[UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_grants(self):
        if self.transfer_frames and not self.analyze_visual:
            raise ValueError("Frame transfer requires visual analysis permission")
        if self.store_dialogue and not self.analyze_audio:
            raise ValueError("Dialogue storage requires audio analysis permission")
        if self.transfer_dialogue and not (self.store_dialogue and self.transfer_frames):
            raise ValueError("Dialogue transfer requires frame transfer and dialogue storage")
        if (
            any(
                (
                    self.customer_preview,
                    self.commercial_picture,
                    self.commercial_audio,
                    self.commercial_dialogue,
                )
            )
            and not self.license_reference
        ):
            raise ValueError("Customer or commercial permissions need a license reference")
        if (self.private_audio or self.private_dialogue) and not self.private_draft:
            raise ValueError("Private audio and dialogue need private draft approval")
        if self.private_draft and not (self.private_authorization_ref or self.license_reference):
            raise ValueError("Private drafts need a written authorization reference")
        if self.valid_from and self.valid_until and self.valid_until < self.valid_from:
            raise ValueError("License end date must follow its start date")
        return self


class ImportSource(Record):
    """An explicitly supplied local file and its independent acquisition record."""

    key: str = Field(min_length=1, max_length=120)
    path: Path
    source_type: Literal["UPLOAD", "DISCOVERY", "GENERATED"] = "UPLOAD"
    source_ref: str | None = Field(None, max_length=1000)
    description: str = Field("", max_length=500)
    tags: list[str] = Field(default_factory=list, max_length=30)
    permissions: Permissions
    sha256: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")


class Manifest(Record):
    """One idempotent operator request with a bounded inference allowance."""

    key: str = Field(min_length=1, max_length=120)
    items: list[ImportSource] = Field(min_length=1, max_length=1000)
    concurrency: int = Field(1, ge=1, le=4)
    inference_requests: int = Field(0, ge=0, le=2000)
    operator_account: UUID | None = None

    @model_validator(mode="after")
    def validate_manifest(self):
        if len({item.key for item in self.items}) != len(self.items):
            raise ValueError("Each manifest item needs a unique key")
        if self.inference_requests and self.operator_account is None:
            raise ValueError("An inference budget requires an explicit operator account")
        if not self.inference_requests and self.operator_account is not None:
            raise ValueError("A zero-request batch uses no operator account")
        return self


class MomentFilters(Record):
    """Filter the authorized corpus before ranking its current moment cards."""

    q: str = Field("", max_length=160)
    dialogue: str | None = Field(None, min_length=1, max_length=160)
    language: str | None = Field(None, pattern=r"^[a-z]{2,3}$")
    min_duration_ms: int | None = Field(None, ge=1)
    max_duration_ms: int | None = Field(None, ge=1)
    composition: str | None = Field(None, min_length=1, max_length=160)
    audio_dependence: Literal["ESSENTIAL", "HELPFUL", "NOT_NEEDED", "UNKNOWN"] | None = None
    analysis_status: Literal["SUCCEEDED", "PARTIAL"] | None = None
    permission: Literal["PRIVATE_REFERENCE", "COMMERCIAL_PICTURE", "CUSTOMER_PREVIEW"] | None = None
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0)

    @model_validator(mode="after")
    def valid_duration(self):
        if (
            self.min_duration_ms
            and self.max_duration_ms
            and self.min_duration_ms > self.max_duration_ms
        ):
            raise ValueError("Minimum duration must not exceed maximum duration")
        return self
