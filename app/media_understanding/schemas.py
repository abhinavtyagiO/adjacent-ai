"""Contracts for original-clock frame evidence and reviewable audiovisual moments."""

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from app.transcription.schemas import Interval, Record

# Pin the visual cache when sampling or visual observation rules change.
EVIDENCE_VERSION = 1
MAX_FRAMES = 12
MAX_MOMENTS = 8

AudioState = Literal[
    "DIALOGUE", "NO_AUDIO", "UNCERTAIN_SPEECH", "TRANSCRIPT_MISSING", "DIALOGUE_WITHHELD"
]
Dependence = Literal["ESSENTIAL", "HELPFUL", "NOT_NEEDED", "UNKNOWN"]


class Consent(Record):
    """Explicit permission to send evidence to the connected account for this job."""

    allow_plan_inference: StrictBool = False
    allow_frame_transfer: StrictBool = False
    allow_dialogue_transfer: StrictBool = False

    @model_validator(mode="after")
    def valid_transfer(self) -> Self:
        if self.allow_plan_inference != self.allow_frame_transfer:
            raise ValueError("Plan usage and frame transfer must both be confirmed")
        if self.allow_dialogue_transfer and not self.allow_plan_inference:
            raise ValueError("Dialogue transfer requires an authorized model request")
        return self


class UnderstandRequest(Consent):
    """Read this analysis's latest transcript, or use the newest completed one on the asset."""

    transcript_analysis_id: UUID | None = None


class Frame(Record):
    """Immutable visual evidence located on the original video timeline."""

    id: str = Field(pattern=r"^f\d{3}$")
    at_ms: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Observation(Record):
    """Record visible behavior separately from guesses about emotion or intent."""

    frame_ids: list[str] = Field(min_length=1, max_length=MAX_FRAMES)
    action: str = Field(min_length=1, max_length=420)
    expression: str | None = Field(max_length=280)
    framing: str = Field(min_length=1, max_length=300)
    limitations: list[str] = Field(max_length=4)


class VisualResult(Record):
    """Visual framing and actions reasoned from the sampled frames alone."""

    observations: list[Observation] = Field(min_length=1, max_length=MAX_FRAMES)


class DialogueLink(Record):
    """Connect a source speech segment to a visible reaction with a short explanation."""

    segment_id: int = Field(ge=1)
    reaction_frame_id: str
    relation: str = Field(min_length=1, max_length=400)


class Moment(Interval):
    """One reusable moment with visual, narrative and bounded dialogue evidence."""

    key: str = Field(pattern=r"^m[1-8]$")
    title: str = Field(min_length=1, max_length=160)
    action: str = Field(min_length=1, max_length=650)
    expression: str | None = Field(max_length=350)
    frame_ids: list[str] = Field(min_length=1, max_length=MAX_FRAMES)
    dialogue: list[DialogueLink] = Field(max_length=8)
    interpretations: list[str] = Field(min_length=1, max_length=5)
    creative_uses: list[str] = Field(min_length=1, max_length=5)
    storytelling_mechanisms: list[str] = Field(min_length=1, max_length=5)
    unsuitable_contexts: list[str] = Field(min_length=1, max_length=5)
    audio_dependence: Dependence
    audio_reason: str = Field(min_length=1, max_length=400)
    composition: str = Field(min_length=1, max_length=500)
    uncertainty: list[str] = Field(max_length=6)

    @model_validator(mode="after")
    def bounded_text(self) -> Self:
        """Keep each item searchable and safe to store as PostgreSQL text."""
        for name in (
            "interpretations",
            "creative_uses",
            "storytelling_mechanisms",
            "unsuitable_contexts",
            "uncertainty",
        ):
            if any(not item.strip() or len(item) > 350 for item in getattr(self, name)):
                raise ValueError("List entries must contain up to 350 characters")
        if r"\u0000" in self.model_dump_json().replace(r"\\u0000", ""):
            raise ValueError("Text must not contain null bytes")
        return self


class MomentCandidates(Record):
    """Read the envelope before checking each returned card independently."""

    moments: list[Any] = Field(max_length=MAX_MOMENTS)
    reason: str | None = Field(max_length=400)


class MomentResult(MomentCandidates):
    """Request typed cards and allow the model to abstain when no moment is useful."""

    moments: list[Moment] = Field(max_length=MAX_MOMENTS)


class MomentCorrection(Record):
    """Replace a reviewed card while retaining the original revision."""

    expected_revision: int = Field(ge=1)
    moment: Moment


class MomentRecord(Record):
    """A moment with immutable evidence links and the exact transcript citation text."""

    analysis_id: UUID
    asset_id: UUID
    revision: int
    audio_state: AudioState
    origin: Literal["MODEL", "USER_CORRECTED"]
    moment: Moment
    dialogue_evidence: list[dict]


class UnderstandingRecord(Record):
    """Public status and provenance for a single private analysis job."""

    id: UUID
    asset_id: UUID
    source_hash: str
    status: Literal["PENDING", "RUNNING", "SUCCEEDED", "PARTIAL", "FAILED"]
    model: str
    parent_id: UUID | None
    transcript_analysis_id: UUID | None
    transcript_revision: int | None
    moment_revision: int | None
    transcript_stale: bool
    audio_state: AudioState
    frames: list[Frame]
    observations: list[Observation]
    diagnostics: dict
    usage: list[dict]
    error: dict | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
