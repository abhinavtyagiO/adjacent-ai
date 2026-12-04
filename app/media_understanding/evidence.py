"""Validate that generated or corrected cards reference real, in-range evidence."""

from pydantic import ValidationError

from app.errors import DomainError
from app.media_understanding.schemas import MAX_MOMENTS, AudioState, Moment, MomentCandidates
from app.transcription.schemas import TranscriptRecord

CONTEXT_MS = 500
UNCERTAIN = {"LOW_LOG_PROBABILITY", "POSSIBLE_NON_SPEECH", "REPETITION", "LOW_WORD_PROBABILITY"}
MOMENT_KEYS = {f"m{i}" for i in range(1, MAX_MOMENTS + 1)}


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


def moment_evidence(moment: Moment, frames: list, speech: list, duration_ms: int):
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
    return evidence


def unsupported_audio(moment: Moment, evidence: list, state: AudioState):
    """Describe an audio classification the available evidence cannot support."""
    if state == "NO_AUDIO":
        if moment.audio_dependence not in {"NOT_NEEDED", "UNKNOWN"}:
            return "A silent source cannot depend on speech"
    elif state != "DIALOGUE":
        if moment.audio_dependence != "UNKNOWN":
            return "Mark unavailable or uncertain sound dependence unknown"
    elif moment.audio_dependence in {"ESSENTIAL", "HELPFUL"} and not any(
        not row["uncertain"] for row in evidence
    ):
        return "Sound dependence needs reliable linked dialogue"
    return None


def validate_moment(
    moment: Moment, frames: list, speech: list, state: AudioState, duration_ms: int
):
    """Ask a human editor to correct unsupported claims before saving their card."""
    evidence = moment_evidence(moment, frames, speech, duration_ms)
    if message := unsupported_audio(moment, evidence, state):
        raise DomainError("MOMENT_AUDIO_UNSUPPORTED", message, 422)
    return evidence


def validate_moments(result: MomentCandidates, frames, speech, state, duration_ms, windows=None):
    """Keep grounded cards independently and record decisions without raw model content."""
    accepted = []
    rejected = []
    normalized = []
    keys = set()
    expected = {w["key"]: (w["start_ms"], w["end_ms"]) for w in windows or []}
    for index, candidate in enumerate(result.moments):
        key = candidate.get("key") if isinstance(candidate, dict) else None
        ref = {"index": index, "key": key if isinstance(key, str) and key in MOMENT_KEYS else None}
        try:
            moment = Moment.model_validate(candidate)
            ref["key"] = moment.key
            if moment.key in keys:
                raise DomainError("MOMENT_EVIDENCE_INVALID", "Moment identifiers must be distinct")
            if windows is not None and expected.get(moment.key) != (moment.start_ms, moment.end_ms):
                raise DomainError(
                    "MOMENT_REFRESH_INVALID", "Refresh must preserve the requested moment ranges"
                )
            evidence = moment_evidence(moment, frames, speech, duration_ms)
        except ValidationError as exc:
            fields = {
                error["loc"][0]
                for error in exc.errors(include_input=False, include_context=False)
                if error["loc"] and error["loc"][0] in Moment.model_fields
            }
            rejected.append(
                {
                    **ref,
                    "code": "MOMENT_SCHEMA_INVALID",
                    "message": "Card does not match the schema",
                    "fields": sorted(fields),
                }
            )
            continue
        except DomainError as exc:
            rejected.append({**ref, "code": exc.code, "message": exc.message})
            continue

        if message := unsupported_audio(moment, evidence, state):
            normalized.append(
                {
                    **ref,
                    "code": "MOMENT_AUDIO_UNSUPPORTED",
                    "message": message,
                    "original_dependence": moment.audio_dependence,
                }
            )
            # The visual evidence is valid. Drop the unsupported audio interpretation and links.
            moment = moment.model_copy(
                update={
                    "audio_dependence": "UNKNOWN",
                    "audio_reason": "The available evidence leaves the role of sound uncertain.",
                    "dialogue": [],
                }
            )
            evidence = []
        keys.add(moment.key)
        accepted.append((moment, evidence))

    return accepted, {
        "generated_count": len(result.moments),
        "accepted_count": len(accepted),
        "rejected_count": len(rejected),
        "rejected": rejected,
        "normalized_audio": normalized,
        "unrefreshed_keys": sorted(expected.keys() - keys),
    }
