"""Validate that generated or corrected cards reference real, in-range evidence."""

from app.errors import DomainError
from app.media_understanding.schemas import AudioState, Moment, MomentResult
from app.transcription.schemas import TranscriptRecord

CONTEXT_MS = 500
UNCERTAIN = {"LOW_LOG_PROBABILITY", "POSSIBLE_NON_SPEECH", "REPETITION", "LOW_WORD_PROBABILITY"}


def audio_context(asset, transcript: TranscriptRecord | None, consent: dict):
    """Tell the model exactly which speech is available, distinct from silence."""
    if not asset.details.get("audio_streams") or (transcript and transcript.outcome == "NO_AUDIO"):
        return "NO_AUDIO", []
    if transcript is None:
        return "TRANSCRIPT_MISSING", []
    if not consent["allow_dialogue_transfer"]:
        return "DIALOGUE_WITHHELD", []
    rows = [
        {
            "id": row.id,
            "start_ms": row.start_ms,
            "end_ms": row.end_ms,
            "text": row.text,
            "uncertain": row.origin != "USER_CORRECTED" and bool(UNCERTAIN.intersection(row.flags)),
            "origin": row.origin,
        }
        for row in transcript.segments
        if row.text
    ]
    state = "DIALOGUE" if any(not row["uncertain"] for row in rows) else "UNCERTAIN_SPEECH"
    return state, rows


def overlaps(start, end, segment):
    """Include a short lead-in or follow-on while rejecting unrelated dialogue."""
    return segment["start_ms"] < end + CONTEXT_MS and segment["end_ms"] > start - CONTEXT_MS


def validate_visual(observations, frames):
    """Reject visual observations with invented or repeated frame IDs."""
    known = {frame["id"] for frame in frames}
    for obs in observations:
        if len(set(obs.frame_ids)) != len(obs.frame_ids) or set(obs.frame_ids) - known:
            raise DomainError(
                "VISION_EVIDENCE_INVALID", "An observation cites an unknown frame", 422
            )


def validate_moment(
    moment: Moment, frames: list, speech: list, state: AudioState, duration_ms: int
):
    """Pin each card to real frames and attach exact dialogue with its temporal relationship."""
    frame_times = {frame["id"]: frame["at_ms"] for frame in frames}
    if (
        moment.end_ms > duration_ms
        or len(set(moment.frame_ids)) != len(moment.frame_ids)
        or any(
            key not in frame_times or not moment.start_ms <= frame_times[key] < moment.end_ms
            for key in moment.frame_ids
        )
    ):
        raise DomainError(
            "MOMENT_EVIDENCE_INVALID", "Use source frames inside the moment range", 422
        )
    segments = {s["id"]: s for s in speech}
    evidence = []
    seen = set()
    for link in moment.dialogue:
        segment = segments.get(link.segment_id)
        pair = (link.segment_id, link.reaction_frame_id)
        if (
            pair in seen
            or segment is None
            or link.reaction_frame_id not in moment.frame_ids
            or not overlaps(moment.start_ms, moment.end_ms, segment)
        ):
            raise DomainError(
                "MOMENT_EVIDENCE_INVALID",
                "Dialogue must cite an in-range reaction and source speech",
                422,
            )
        seen.add(pair)
        at = frame_times[link.reaction_frame_id]
        timing = (
            "BEFORE_REACTION"
            if segment["end_ms"] <= at
            else ("AFTER_REACTION" if segment["start_ms"] > at else "AT_REACTION")
        )
        evidence.append(
            {
                **segment,
                "reaction_frame_id": link.reaction_frame_id,
                "timing": timing,
            }
        )
    if state == "NO_AUDIO":
        if moment.audio_dependence not in {"NOT_NEEDED", "UNKNOWN"}:
            raise DomainError(
                "MOMENT_AUDIO_UNSUPPORTED", "A silent source cannot depend on speech", 422
            )
    elif state != "DIALOGUE":
        if moment.audio_dependence != "UNKNOWN":
            raise DomainError(
                "MOMENT_AUDIO_UNSUPPORTED",
                "Mark unavailable or uncertain sound dependence unknown",
                422,
            )
    elif moment.audio_dependence in {"ESSENTIAL", "HELPFUL"} and not any(
        not row["uncertain"] for row in evidence
    ):
        raise DomainError(
            "MOMENT_AUDIO_UNSUPPORTED", "Sound dependence needs reliable linked dialogue", 422
        )
    return evidence


def validate_moments(result: MomentResult, frames, speech, state, duration_ms, windows=None):
    """Check the entire model output before writing a new indexed revision."""
    keys = {item.key for item in result.moments}
    if len(keys) != len(result.moments):
        raise DomainError("MOMENT_EVIDENCE_INVALID", "Moment identifiers must be distinct", 422)
    if windows is not None and {
        (item.key, item.start_ms, item.end_ms) for item in result.moments
    } != {(item["key"], item["start_ms"], item["end_ms"]) for item in windows}:
        raise DomainError(
            "MOMENT_REFRESH_INVALID", "Refresh must preserve the requested moment ranges", 422
        )
    return {
        item.key: validate_moment(item, frames, speech, state, duration_ms)
        for item in result.moments
    }
