"""Read and extract one original audio track on the original video clock."""

import wave
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from app.errors import DomainError
from app.transcription.schemas import AudioTrack


def stream_start(stream: dict) -> Fraction | None:
    """Prefer exact stream ticks to rounded FFprobe seconds."""
    try:
        return int(stream["start_pts"]) * Fraction(stream["time_base"])
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        try:
            return Fraction(stream["start_time"])
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            return None


@dataclass(frozen=True)
class AudioSource:
    """Selected stream plus the exact video clock origin needed for sample alignment."""

    track: AudioTrack
    video_start: Fraction


def choose_audio(
    raw: dict, duration_seconds: float, stream_index: int | None
) -> AudioSource | None:
    """Use the requested FFprobe stream, or the default track then the first audio track."""
    streams = raw.get("streams", [])
    audio = [item for item in streams if item["codec_type"] == "audio"]
    if stream_index is not None:
        audio = [item for item in audio if item["index"] == stream_index]
        if not audio:
            raise DomainError("AUDIO_STREAM_NOT_FOUND", "The original has no such audio track", 422)
    if not audio:
        return None
    chosen = min(
        audio, key=lambda row: (not row.get("disposition", {}).get("default"), row["index"])
    )
    video = next(item for item in streams if item["codec_type"] == "video")
    video_start = stream_start(video)
    if video_start is None:
        raise DomainError("VIDEO_TIMELINE_UNAVAILABLE", "The original video has no start time", 422)
    start = stream_start(chosen)
    # Use the original video duration validated during upload, not the duration of a derivative.
    return AudioSource(
        AudioTrack(
            index=chosen["index"],
            offset_ms=round((start - video_start) * 1000) if start is not None else None,
            language_tag=chosen.get("tags", {}).get("language"),
            video_duration_ms=round(duration_seconds * 1000),
        ),
        video_start,
    )


def extract_audio(
    processor, original: Path, source: AudioSource, target: Path, *, sample_rate=16000, channels=1
) -> bool:
    """Write bounded PCM aligned to video zero and report if samples exist."""
    video_start = float(source.video_start)
    # Copy source PTS. Pad late audio and trim early audio against the video's first frame.
    filters = f"asetpts=PTS-({video_start:.9f})/TB,aresample={sample_rate}:async=1:first_pts=0"
    processor.ffmpeg(
        original,
        "-map",
        f"0:{source.track.index}",
        "-vn",
        "-sn",
        "-dn",
        "-af",
        filters,
        "-ac",
        str(channels),
        "-c:a",
        "pcm_s16le",
        "-t",
        f"{source.track.video_duration_ms / 1000:.3f}",
        target,
        code="AUDIO_EXTRACTION_FAILED",
        copy_timestamps=True,
    )
    try:
        with wave.open(str(target)) as audio:
            return audio.getnframes() > 0
    except (wave.Error, EOFError) as exc:
        raise DomainError(
            "AUDIO_EXTRACTION_FAILED", "The extracted audio could not be read", 422
        ) from exc
