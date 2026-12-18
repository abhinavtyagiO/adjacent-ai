"""Bounded model outputs and private API inputs for media-aware generation."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt, model_validator

from app.creative.schemas import MIN_VIDEO_SECONDS, GenerationRequest, Short, Text
from app.schemas import Schema

Use = Literal["PRIVATE_DRAFT", "COMMERCIAL"]
Format = Literal["FULL_FRAME_REACTION", "KEYED_REACTION", "TEXT_OVER_BACKGROUND", "SILENT_UGC"]
Role = Literal["PICTURE", "FOREGROUND", "BACKGROUND", "MUSIC"]
Mode = Literal["MUTE", "ORIGINAL", "DIALOGUE", "SUBTITLES"]
Millisecond = Annotated[StrictInt, Field(ge=0, le=180_000)]
Copy = Annotated[str, Field(min_length=1, max_length=110)]
Alias = Annotated[str, Field(pattern=r"^[mba][1-9][0-9]{0,3}$")]
RequestKey = Annotated[str, Field(pattern=r"^[a-zA-Z0-9._-]{1,100}$")]


class RunRequest(GenerationRequest):
    """An explicit request authorizes the stated number of inference calls."""

    preferred_format: (
        Literal["FULL_FRAME_REACTION", "TEXT_OVER_BACKGROUND", "KEYED_REACTION"] | None
    ) = None
    request_key: RequestKey
    parent_run_id: UUID | None = None
    intended_use: Use = "PRIVATE_DRAFT"
    inference_requests: int = Field(2, ge=0, le=3, strict=True)
    third_call: Literal["RECOVERY", "REFINEMENT"] = "RECOVERY"
    auto_render: StrictBool = False
    region: Short | None = None
    channel: Short | None = None
    duration_seconds: int | None = Field(None, ge=MIN_VIDEO_SECONDS, le=60)


class Range(Schema):
    """Half-open interval, relative to original video or to output."""

    start_ms: Millisecond
    end_ms: Millisecond

    @model_validator(mode="after")
    def ordered(self):
        if self.start_ms >= self.end_ms:
            raise ValueError("End must follow start")
        return self

    @property
    def duration(self):
        return self.end_ms - self.start_ms


class Slot(Schema):
    """A model may select only an offered alias and its allowed mode."""

    role: Role
    ref: Alias
    source: Range | None
    output: Range
    audio: Mode
    segment_ids: list[Annotated[int, Field(ge=1)]] = Field(max_length=8)


class Beat(Schema):
    role: Literal["HOOK", "SETUP", "TURN", "PRODUCT_CONNECTION", "PAYOFF"]
    visual: Short
    output: Range
    caption: Copy | None
    caption_time: Range | None
    anchor_ref: Alias | None
    anchor_frame_id: Annotated[str, Field(pattern=r"^f\d{3}$")] | None
    anchor_output_ms: Millisecond | None


class Claim(Schema):
    text: Short
    evidence_ids: list[Short] = Field(min_length=1, max_length=5)


class Plan(Schema):
    """Proposed purpose, viewer copy and a precise source-to-output timeline."""

    key: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,40}$")]
    starting_point: Literal["BRAND", "MEDIA"]
    purpose: Short
    objective: Short
    audience: Short
    audience_origin: Literal["BRIEF", "BIP", "HYPOTHESIS"]
    audience_response: Short
    offering_key: Annotated[str, Field(max_length=2048)] | None
    evidence_ids: list[Short] = Field(min_length=1, max_length=10)
    format: Format
    duration_ms: Annotated[StrictInt, Field(ge=MIN_VIDEO_SECONDS * 1000, le=60_000)]
    mechanism: Short
    driver: Literal["RECOGNITION", "CURIOSITY", "DESIRE", "RELEVANCE"]
    hook: Copy
    alternative_hooks: list[Copy] = Field(max_length=3)
    payoff: Short
    cta: Copy | None
    beats: list[Beat] = Field(min_length=1, max_length=5)
    slots: list[Slot] = Field(min_length=1, max_length=3)
    claims: list[Claim] = Field(max_length=8)
    fit_reason: Text


class PlannerResult(Schema):
    plans: list[Plan] = Field(max_length=8)
    no_fit_reason: Short | None


class Assessment(Schema):
    key: Short
    decision: Literal["SELECT", "REVIEW", "REJECT"]
    purpose_fit: Literal["SUPPORTED", "WEAK"]
    copy_grounding: Literal["SUPPORTED", "REVIEW", "UNSUPPORTED"]
    media_fit: Literal["SUPPORTED", "WEAK"]
    background_fit: Literal["SUPPORTED", "WEAK", "NOT_APPLICABLE"]
    timing: Literal["SUPPORTED", "WEAK"]
    reason: Text
    counterevidence: Short | None


Score = Annotated[StrictInt, Field(ge=1, le=5)]


class CreativeScores(Schema):
    """Use a shared rubric so good concepts still leave measurable room to improve."""

    opening: Score
    hook: Score
    synergy: Score
    pacing: Score
    payoff: Score
    marketing_value: Score


class ClaimFreeCopy(Schema):
    """Replace every visible caption in order while retaining the evaluated timing and footage."""

    captions: list[Copy] = Field(min_length=1, max_length=5)
    payoff: Short
    reason: Short


class QualityAssessment(Assessment):
    opening_second: Literal["SUPPORTED", "WEAK"]
    hook_media_alignment: Literal["SUPPORTED", "WEAK"]
    pacing: Literal["SUPPORTED", "WEAK"]
    storytelling: Literal["SUPPORTED", "WEAK"]
    payoff_fit: Literal["SUPPORTED", "WEAK"]
    scores: CreativeScores | None = None
    claim_free_copy: ClaimFreeCopy | None = None


class LegacyEvaluationResult(Schema):
    assessments: list[Assessment] = Field(max_length=8)
    overlap_groups: list[list[Short]] = Field(max_length=8)
    no_fit_reason: Short | None


class EvaluationResult(LegacyEvaluationResult):
    assessments: list[QualityAssessment] = Field(max_length=8)


class ScoredAssessment(QualityAssessment):
    scores: CreativeScores


class RefinementResult(Schema):
    """Compare one concrete revision to a validated baseline, then judge the exact revision."""

    decision: Literal["IMPROVED", "NO_IMPROVEMENT"]
    revision: Plan | None
    final_assessment: ScoredAssessment | None
    reason: Text

    @model_validator(mode="after")
    def complete_comparison(self):
        has_revision = self.revision is not None and self.final_assessment is not None
        if (self.revision is None) != (self.final_assessment is None) or (
            self.decision == "IMPROVED" and not has_revision
        ):
            raise ValueError("Include both the revised plan and its final assessment")
        return self


class Approval(Schema):
    acknowledge_claim_review: Literal[True]


class RecommendationFeedback(Schema):
    status: Literal["SAVED", "DISCARDED"]
    reason: Annotated[str, Field(max_length=400)] | None = None


class RenderSubmission(Schema):
    request_key: RequestKey


class CaptionEdit(Schema):
    beat_index: int = Field(ge=0, le=4)
    text: Copy


class Regenerate(Schema):
    """Caption and layout edits reuse the parent research and media."""

    expected_revision: int = Field(ge=1)
    caption_edits: list[CaptionEdit] = Field(default_factory=list, max_length=5)
    caption_y: float | None = Field(None, ge=0.15, le=0.78)
    mute_audio: StrictBool = False
    replace_media: dict[Role, Alias] = Field(default_factory=dict, max_length=3)

    @model_validator(mode="after")
    def has_change(self):
        if not (
            self.caption_edits
            or self.caption_y is not None
            or self.replace_media
            or self.mute_audio
        ):
            raise ValueError("Supply a caption, placement, media or sound change")
        if len({entry.beat_index for entry in self.caption_edits}) != len(self.caption_edits):
            raise ValueError("Edit each beat once")
        return self


class HookCandidate(Schema):
    pattern_id: Short
    text: Copy


class HookBatch(Schema):
    hooks: list[HookCandidate] = Field(min_length=1, max_length=7)
