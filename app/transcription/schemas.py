"""Versioned contracts for audio analysis, machine transcripts and user corrections."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

MODEL_REVISION = "536b0662742c02347bc0e980a01041f333bce120"
ENGINE_VERSION = "faster-whisper-1.2.1/ctranslate2-4.7.1"

JobStatus = Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED"]
Outcome = Literal["TRANSCRIBED", "NO_AUDIO", "NO_RELIABLE_SPEECH"]
SpeechFlag = Literal[
    "LOW_LOG_PROBABILITY", "POSSIBLE_NON_SPEECH", "REPETITION", "LOW_WORD_PROBABILITY"
]


class Record(BaseModel):
    """Reject unexpected fields and nonfinite data in persisted contracts."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AnalysisRequest(Record):
    """Choose a track and explicitly allow the two private uses required for transcription."""

    allow_audio_analysis: StrictBool
    allow_dialogue_storage: StrictBool
    stream_index: int | None = Field(None, ge=0, le=1024)
    language_hint: str | None = Field(None, pattern=r"^[a-z]{2,3}$")
    word_timestamps: StrictBool | None = None


class TranscriptionConfig(Record):
    """Freeze the model and decoding settings that affect a transcript."""

    schema_version: Literal[1] = 1
    engine: Literal["faster-whisper-1.2.1/ctranslate2-4.7.1"] = ENGINE_VERSION
    model_name: str = Field(min_length=1, max_length=100)
    model_revision: str = Field(min_length=1, max_length=100)
    device: Literal["cpu", "cuda"]
    compute_type: Literal["int8", "float32", "float16", "int8_float16"]
    beam_size: int = Field(ge=1, le=10)
    vad_filter: bool
    word_timestamps: bool
    language_hint: str | None


class AudioTrack(Record):
    """Identify one original stream and its signed offset from the first video timestamp."""

    index: int = Field(ge=0)
    offset_ms: int | None
    language_tag: str | None
    video_duration_ms: int = Field(gt=0)


class Interval(Record):
    """Half-open time range on the original video timeline, in integer milliseconds."""

    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end_ms <= self.start_ms:
            raise ValueError("The end must follow the start")
        return self


class TimedWord(Interval):
    """A word aligned by the decoder, with its reported probability."""

    text: str
    probability: float | None = Field(None, ge=0, le=1)


class TranscriptSegment(Interval):
    """Stable segment ID, text, original timing and speech uncertainty."""

    id: int = Field(ge=1)
    text: str = Field(max_length=5000)
    origin: Literal["MACHINE", "USER_CORRECTED"] = "MACHINE"
    avg_logprob: float | None = None
    no_speech_probability: float | None = Field(None, ge=0, le=1)
    compression_ratio: float | None = Field(None, ge=0)
    flags: list[SpeechFlag] = Field(default_factory=list)
    words: list[TimedWord] | None = None


class TranscriptData(Record):
    """Immutable machine result. A language estimate applies to the recording as a whole."""

    outcome: Outcome
    audio: AudioTrack | None
    language: str | None = None
    language_probability: float | None = Field(None, ge=0, le=1)
    warnings: list[str] = Field(default_factory=list)
    segments: list[TranscriptSegment] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_source_ranges(self) -> Self:
        if self.audio is None:
            if self.outcome != "NO_AUDIO" or self.segments:
                raise ValueError("A missing audio track cannot contain speech")
            return self
        if self.outcome == "NO_AUDIO" or (self.outcome == "TRANSCRIBED" and not self.segments):
            raise ValueError("Transcript outcome must reflect the audio and segments")
        if len({segment.id for segment in self.segments}) != len(self.segments) or any(
            segment.end_ms > self.audio.video_duration_ms for segment in self.segments
        ):
            raise ValueError("Each segment needs a distinct ID and a range within the video")
        return self


class AnalysisRecord(Record):
    """Status and provenance without dialogue text, storage paths or lease credentials."""

    id: UUID
    asset_id: UUID
    source_hash: str
    status: JobStatus
    requested_stream_index: int | None
    config: TranscriptionConfig
    permissions: dict[str, str]
    outcome: Outcome | None
    audio: AudioTrack | None
    transcript_revision: int | None
    cache_hit: bool
    diagnostics: dict
    error: dict | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class SegmentCorrection(Record):
    """Replace one segment's words. Empty text suppresses an incorrect line."""

    segment_id: int = Field(ge=1)
    text: str = Field(max_length=5000, pattern=r"^[^\x00]*$")


class TranscriptCorrection(Record):
    """Apply text-only changes to exactly one known revision."""

    expected_revision: int = Field(ge=1)
    changes: list[SegmentCorrection] = Field(min_length=1, max_length=100)
    refresh_understanding_id: UUID | None = None
    confirm_refresh_plan_usage: StrictBool = False

    @model_validator(mode="after")
    def distinct_segments(self) -> Self:
        if bool(self.refresh_understanding_id) != self.confirm_refresh_plan_usage:
            raise ValueError("Provide the analysis and explicitly approve sending revised dialogue")
        if len(self.changes) != len({change.segment_id for change in self.changes}):
            raise ValueError("Each segment can be corrected once per request")
        return self


class TranscriptRecord(TranscriptData):
    """A machine result or immutable correction revision for one analysis."""

    analysis_id: UUID
    revision: int
    updated_at: datetime
